"""Bộ giải Captcha SVG 2 tầng cục bộ (<5ms) cho cổng Hóa đơn điện tử (`hoadondientu.gdt.gov.vn`).

Chuyển đổi 1-1 từ `content/captcha-svg.js` (Tầng 1) và `content/giai_svg.js` (Tầng 2) + `content/hddt.js`:
- Tầng 1 (`svg-local`): Tách `<path>` không có `fill="none"`, chuẩn hóa chuỗi lệnh & tọa độ theo chiều cao = 1,
  sắp xếp từ trái sang phải theo tâm `cx`, so khớp với `assets/svg_captcha_templates.json` bằng khoảng cách L1 trung bình.
  Chấp nhận khi `confidence >= 80` và kết quả khớp `^[A-Za-z0-9]{4,8}$`.
- Tầng 2 (`svg-sig`): Dự phòng bằng chữ ký chuỗi lệnh `M`/`Q`/`Z` đối chiếu với `assets/bang_svg.json`.
  Chấp nhận khi `soDuongChu > 0`, `soNhanDuoc == soDuongChu`, và kết quả khớp `^[A-Za-z0-9]{4,8}$`.
"""

from __future__ import annotations

import base64
import json
import math
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

from core.config import get_bundled_assets_dir
from core.license.hwid import js_math_round

MIN_SVG_CONFIDENCE = 80
_VALID_CAPTCHA_RE = re.compile(r"^[A-Za-z0-9]{4,8}$")

_PATH_TAG_RE = re.compile(r"<path\b[^>]*>", re.IGNORECASE)
_FILL_NONE_ATTR_RE = re.compile(r"""\bfill\s*=\s*(["'])none\1""", re.IGNORECASE)
_STYLE_FILL_NONE_RE = re.compile(r"""\bstyle\s*=\s*(["'])[^"']*\bfill\s*:\s*none\b""", re.IGNORECASE)
_D_ATTR_RE = re.compile(r"""\bd\s*=\s*(["'])([^"']+)\1""", re.IGNORECASE)
_CMD_RE = re.compile(r"[A-Za-z]")
_NUM_RE = re.compile(r"-?\d*\.?\d+(?:[eE]-?\d+)?")

_MQZ_SEG_RE = re.compile(r"([MQZmqz])([^MQZmqz]*)")
_FIRST_NUM_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")
_SVG_DATA_URI_RE = re.compile(r"^data:image/svg\+xml(?:;([^,]*))?,(.*)$", re.IGNORECASE | re.DOTALL)


def extract_svg_text(raw_or_data_uri: str) -> str:
    """Giải mã chuỗi SVG thuần hoặc `data:image/svg+xml;base64,...` thành XML SVG."""
    src = str(raw_or_data_uri or "").strip()
    if not src:
        return ""
    if "<svg" in src.lower() or "<path" in src.lower():
        return src

    match = _SVG_DATA_URI_RE.match(src)
    if not match:
        return ""
    params = (match.group(1) or "").lower()
    body = match.group(2) or ""
    if "base64" in params:
        for candidate in (urllib.parse.unquote(body), body):
            try:
                return base64.b64decode(candidate).decode("utf-8", errors="replace")
            except Exception:
                continue
        return ""
    try:
        return urllib.parse.unquote(body)
    except Exception:
        return body


def normalize_path(d: str) -> dict[str, Any] | None:
    """Chuẩn hóa path: chuỗi lệnh + tọa độ đưa về khung cao = 1 (khớp 100% `captcha-svg.js`)."""
    cmds_match = _CMD_RE.findall(d)
    nums_match = _NUM_RE.findall(d)
    if not cmds_match or not nums_match or len(nums_match) < 2:
        return None

    cmds = "".join(cmds_match)
    try:
        nums = [float(n) for n in nums_match]
    except ValueError:
        return None

    x0 = math.inf
    x1 = -math.inf
    y0 = math.inf
    y1 = -math.inf

    for i in range(0, len(nums) - 1, 2):
        x = nums[i]
        y = nums[i + 1]
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        if x < x0:
            x0 = x
        if x > x1:
            x1 = x
        if y < y0:
            y0 = y
        if y > y1:
            y1 = y

    if not (math.isfinite(y0) and math.isfinite(y1)):
        return None

    size = (y1 - y0) or 1.0
    pts = [((v - y0) if (i % 2) else (v - x0)) / size for i, v in enumerate(nums)]
    return {
        "cmds": cmds,
        "pts": pts,
        "cx": (x0 + x1) / 2.0,
        "aspect": (x1 - x0) / size,
    }


def parse_svg_captcha(svg: str) -> list[dict[str, Any]]:
    """Tách các `<path>` ký tự (bỏ qua nét nhiễu `fill="none"`), sắp xếp từ trái sang phải."""
    if not isinstance(svg, str) or not svg:
        return []
    glyphs: list[dict[str, Any]] = []
    for match in _PATH_TAG_RE.finditer(svg):
        tag = match.group(0)
        if _FILL_NONE_ATTR_RE.search(tag):
            continue
        if _STYLE_FILL_NONE_RE.search(tag):
            continue
        d_match = _D_ATTR_RE.search(tag)
        if not d_match:
            continue
        norm = normalize_path(d_match.group(2))
        if norm:
            glyphs.append(norm)
    glyphs.sort(key=lambda item: item["cx"])
    return glyphs


def glyph_distance(glyph: dict[str, Any], template: dict[str, Any]) -> float:
    """Tính khoảng cách L1 trung bình giữa 1 glyph và 1 mẫu font SVG."""
    g_cmds = glyph["cmds"]
    t_cmds = template["cmds"]
    g_pts = glyph["pts"]
    t_pts = template["pts"]
    if g_cmds == t_cmds and len(g_pts) == len(t_pts) and len(g_pts) > 0:
        total = 0.0
        for a, b in zip(g_pts, t_pts):
            total += abs(a - b)
        return total / len(g_pts)
    max_len = max(len(g_cmds), len(t_cmds), 1)
    return 1.0 + abs(glyph["aspect"] - float(template["aspect"])) + abs(len(g_cmds) - len(t_cmds)) / max_len


def match_svg_glyphs(
    glyphs: list[dict[str, Any]],
    templates: list[dict[str, Any]],
    charset: str | None = None,
) -> dict[str, Any]:
    """Nhận diện từng ký tự bằng bảng mẫu `svg_captcha_templates.json`."""
    if not glyphs or not templates:
        return {"text": "", "confidence": 0, "chars": []}
    pool = [t for t in templates if t["ch"] in charset] if charset else templates
    if not pool:
        return {"text": "", "confidence": 0, "chars": []}

    chars: list[dict[str, Any]] = []
    for glyph in glyphs:
        best_ch = ""
        best_dist = math.inf
        for tpl in pool:
            dist = glyph_distance(glyph, tpl)
            if dist < best_dist:
                best_ch = str(tpl["ch"])
                best_dist = dist
        chars.append({"ch": best_ch, "distance": best_dist})

    worst = max([0.0] + [float(c["distance"]) for c in chars])
    confidence = max(0, js_math_round(100.0 - worst * 2000.0))
    return {
        "text": "".join(c["ch"] for c in chars),
        "confidence": confidence,
        "chars": chars,
    }


def solve_svg_by_signature(svg: str, bang_svg: dict[str, str]) -> dict[str, Any]:
    """Tầng 2 dự phòng: giải SVG bằng bảng chữ ký lệnh M/Q/Z (khớp 100% `content/giai_svg.js`)."""
    result: dict[str, Any] = {
        "ma": "",
        "soDuongChu": 0,
        "soNhanDuoc": 0,
        "chuKyLa": [],
    }
    if not svg or not bang_svg:
        return result

    d_paths = [m.group(2) for m in _D_ATTR_RE.finditer(svg)]
    if not d_paths:
        return result

    found: list[tuple[float, str]] = []
    for d in d_paths:
        segs = _MQZ_SEG_RE.findall(d)
        if not segs:
            continue
        signature = "".join(cmd.upper() for cmd, _ in segs)
        has_q = "Q" in signature
        if has_q:
            result["soDuongChu"] += 1
        ch = bang_svg.get(signature, "")
        if ch:
            first_num = _FIRST_NUM_RE.search(segs[0][1])
            x_pos = float(first_num.group(0)) if first_num else 0.0
            found.append((x_pos, ch))
            if has_q:
                result["soNhanDuoc"] += 1
        elif has_q and signature not in result["chuKyLa"]:
            result["chuKyLa"].append(signature)

    found.sort(key=lambda item: item[0])
    result["ma"] = "".join(ch for _, ch in found)
    return result


class SvgCaptchaSolver:
    """Bộ giải Captcha SVG 2 tầng nạp sẵn tài nguyên offline."""

    def __init__(
        self,
        templates_path: str | Path | None = None,
        bang_svg_path: str | Path | None = None,
    ) -> None:
        bundled = get_bundled_assets_dir()
        self.templates_path = Path(templates_path) if templates_path else (bundled / "svg_captcha_templates.json")
        self.bang_svg_path = Path(bang_svg_path) if bang_svg_path else (bundled / "bang_svg.json")
        self._templates: list[dict[str, Any]] | None = None
        self._bang_svg: dict[str, str] | None = None

    @property
    def templates(self) -> list[dict[str, Any]]:
        if self._templates is None:
            if self.templates_path.is_file():
                self._templates = json.loads(self.templates_path.read_text(encoding="utf-8"))
            else:
                self._templates = []
        return self._templates

    @property
    def bang_svg(self) -> dict[str, str]:
        if self._bang_svg is None:
            if self.bang_svg_path.is_file():
                self._bang_svg = json.loads(self.bang_svg_path.read_text(encoding="utf-8"))
            else:
                self._bang_svg = {}
        return self._bang_svg

    def get_status(self) -> dict[str, Any]:
        return {
            "ready": bool(self.templates) and bool(self.bang_svg),
            "templateCount": len(self.templates),
            "signatureCount": len(self.bang_svg),
            "templatesPath": str(self.templates_path),
            "bangSvgPath": str(self.bang_svg_path),
        }

    def solve(self, raw_svg: str, *, skip_tier1: bool = False) -> dict[str, Any]:
        """Giải SVG Captcha HDDT theo chuỗi Tầng 1 (`svg-local`) -> Tầng 2 (`svg-sig`)."""
        svg = extract_svg_text(raw_svg)
        if not svg or "<path" not in svg.lower():
            return {
                "ok": False,
                "text": "",
                "confidence": 0,
                "tier": "none",
                "source": "",
                "latencyMs": 0,
                "reason": "Nội dung SVG không chứa thẻ <path> hợp lệ.",
            }

        # Tầng 1: SvgCaptcha (so khớp tọa độ hình học chuẩn hóa)
        if not skip_tier1 and self.templates:
            t0 = time.perf_counter()
            glyphs = parse_svg_captcha(svg)
            res = match_svg_glyphs(glyphs, self.templates)
            latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
            text = str(res.get("text") or "")
            confidence = int(res.get("confidence") or 0)
            if confidence >= MIN_SVG_CONFIDENCE and _VALID_CAPTCHA_RE.match(text):
                return {
                    "ok": True,
                    "text": text,
                    "confidence": confidence,
                    "tier": "tier1",
                    "source": "svg-local",
                    "latencyMs": latency_ms,
                }

        # Tầng 2: giaiSvg (so khớp chữ ký lệnh M/Q/Z)
        if self.bang_svg:
            t1 = time.perf_counter()
            kq = solve_svg_by_signature(svg, self.bang_svg)
            latency_ms = max(1, int(round((time.perf_counter() - t1) * 1000)))
            ma = str(kq.get("ma") or "")
            if (
                ma
                and kq["soDuongChu"] > 0
                and kq["soNhanDuoc"] == kq["soDuongChu"]
                and _VALID_CAPTCHA_RE.match(ma)
            ):
                return {
                    "ok": True,
                    "text": ma,
                    "confidence": 95,
                    "tier": "tier2",
                    "source": "svg-sig",
                    "latencyMs": latency_ms,
                }

        return {
            "ok": False,
            "text": "",
            "confidence": 0,
            "tier": "none",
            "source": "",
            "latencyMs": 0,
            "reason": "Không khớp đủ độ tin cậy ở cả Tầng 1 và Tầng 2 SVG.",
        }


_DEFAULT_SOLVER: SvgCaptchaSolver | None = None


def solve_hddt_svg(raw_svg: str, *, skip_tier1: bool = False) -> dict[str, Any]:
    """Hàm tiện ích dùng chung bộ giải SVG mặc định đã nạp sẵn vào RAM."""
    global _DEFAULT_SOLVER
    if _DEFAULT_SOLVER is None:
        _DEFAULT_SOLVER = SvgCaptchaSolver()
    return _DEFAULT_SOLVER.solve(raw_svg, skip_tier1=skip_tier1)
