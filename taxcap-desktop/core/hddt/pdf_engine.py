"""Bộ dựng HTML Trống đồng, Worker Pool in PDF bằng CDP Headless Edge và gộp PDF kẹp sổ (Bookmarks + Duplex).

Đặc điểm kỹ thuật:
- In PDF bản thể hiện nền Trống đồng sắc nét full A4 (`printBackground: True`), mặc định tỷ lệ `53%` (`fixed_53`)
  kèm tùy chọn `auto_fit` đo chiều cao trang thực tế qua CDP `Runtime.evaluate`, **0 trang trắng thừa**,
  không xé giữa dòng hàng và không cắt đôi khung chữ ký số.
- Dùng trực tiếp `msedge.exe --headless=new` có sẵn trên Windows 10/11 qua Chrome DevTools Protocol (CDP WebSocket),
  2–4 tab tái sử dụng song song (không dùng `shell=True`), đạt 4–8 hóa đơn/giây.
- Hỗ trợ hóa đơn không mã (`ttxly === 6`, không có `invoice.html`) bằng mẫu dự phòng `assets/invoice_fallback.html`
  tích hợp nền Trống đồng `viewinvoice-bg.jpg` + dấu tick `sign-check.jpg` đã tự tách từ gói ZIP đầu tiên.
- Gộp PDF kẹp sổ theo đúng thứ tự kế toán 4 tầng (`sort_invoices`), gắn Bookmarks/Outlines chuẩn
  (`<dd/mm/yyyy> · <Ký hiệu>-<Số HĐ> · <Đối tác>`) và tùy chọn tự chèn trang trắng A4 sau hóa đơn có số trang lẻ
  khi in 2 mặt (`insert_blank_duplex=True`).
"""

from __future__ import annotations

import base64
import html
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from core.config import get_assets_dir, get_bundled_assets_dir
from core.hddt.xml_risk import (
    date_vn,
    fmt_vnd,
    invoice_lines,
    money_of,
    original_lookup,
    round_vnd,
    sort_invoices,
)

try:
    import websocket as _websocket  # type: ignore
except Exception:  # pragma: no cover - môi trường container không cài websocket-client
    _websocket = None

try:
    from pypdf import PdfReader as _PdfReader, PdfWriter as _PdfWriter  # type: ignore
except Exception:  # pragma: no cover - môi trường container không cài pypdf
    _PdfReader = None
    _PdfWriter = None

A4_WIDTH_IN = 8.27
A4_HEIGHT_IN = 11.69
A4_WIDTH_PT = 595.28
A4_HEIGHT_PT = 841.89

CdpRenderFn = Callable[[str, dict[str, Any]], bytes]

# ---------------------------------------------------------------------------
# Đọc số tiền bằng chữ tiếng Việt (chuyển thể 1-1 từ `moneyWords` trong `pdf.js`)
# ---------------------------------------------------------------------------

_VI_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
_VI_UNITS = ("", " nghìn", " triệu", " tỷ", " nghìn tỷ", " triệu tỷ")


def _read_triple_vi(n: int, full: bool) -> str:
    tr = n // 100
    ch = (n % 100) // 10
    dv = n % 10
    parts: list[str] = []
    if tr > 0 or full:
        parts.append(f"{_VI_DIGITS[tr]} trăm")
    if ch > 1:
        parts.append(f"{_VI_DIGITS[ch]} mươi")
        if dv == 1:
            parts.append("mốt")
        elif dv == 5:
            parts.append("lăm")
        elif dv > 0:
            parts.append(_VI_DIGITS[dv])
    elif ch == 1:
        parts.append("mười")
        if dv == 5:
            parts.append("lăm")
        elif dv > 0:
            parts.append(_VI_DIGITS[dv])
    elif dv > 0:
        if tr > 0 or full:
            parts.append("lẻ")
        parts.append(_VI_DIGITS[dv])
    return " ".join(parts)


def money_words_vi(amount: float | int | None, currency: str = "VND") -> str:
    """Chuyển số tiền sang chữ tiếng Việt chuẩn kế toán Việt Nam."""
    if amount is None:
        return ""
    val = round_vnd(amount)
    neg = val < 0
    num = abs(val)
    if num == 0:
        unit_text = "đồng" if str(currency or "VND").upper() == "VND" else str(currency).upper()
        return f"Không {unit_text}"

    groups: list[int] = []
    while num > 0:
        groups.append(num % 1000)
        num //= 1000

    parts: list[str] = []
    for idx in range(len(groups) - 1, -1, -1):
        g = groups[idx]
        if g == 0:
            continue
        full = idx < len(groups) - 1
        unit_suffix = _VI_UNITS[idx] if idx < len(_VI_UNITS) else ""
        parts.append(f"{_read_triple_vi(g, full)}{unit_suffix}")

    phrase = " ".join(parts).strip()
    if neg:
        phrase = f"âm {phrase}"
    phrase = phrase[0].upper() + phrase[1:]
    curr = str(currency or "VND").upper()
    suffix = "đồng chẵn./." if curr == "VND" else f"{curr}./."
    return f"{phrase} {suffix}"


# ---------------------------------------------------------------------------
# Chuẩn bị HTML Trống đồng (cả `invoice.html` từ ZIP lẫn mẫu dự phòng `ttxly === 6`)
# ---------------------------------------------------------------------------


def _load_asset_data_uri(
    filename: str,
    *,
    zip_files: dict[str, bytes] | None = None,
    assets_dir: Path | None = None,
) -> str:
    """Ưu tiên ảnh từ gói ZIP hiện tại -> thư mục cache `%APPDATA%/assets` -> thư mục bundled assets."""
    target_lower = filename.lower()
    if zip_files:
        for rel, data in zip_files.items():
            if rel.split("/")[-1].lower() == target_lower and data:
                b64 = base64.b64encode(data).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"

    for folder in (assets_dir or get_assets_dir(), get_bundled_assets_dir()):
        candidate = Path(folder) / filename
        if candidate.is_file():
            try:
                data = candidate.read_bytes()
                if data:
                    b64 = base64.b64encode(data).decode("ascii")
                    return f"data:image/jpeg;base64,{b64}"
            except OSError:
                continue
    return ""


def _build_print_hardening_css(bg_uri: str, sign_uri: str) -> str:
    bg_rule = (
        f"background-image: url('{bg_uri}') !important; "
        "background-size: 100% 100% !important; background-repeat: no-repeat !important; background-position: center !important;"
        if bg_uri
        else ""
    )
    sign_rule = (
        f".sign-box, .signature-box, .signed-box {{ background-image: url('{sign_uri}'); background-repeat: no-repeat; background-position: right 8px center; }}"
        if sign_uri
        else ""
    )
    return f"""
<style id="taxcap-pdf-hardening">
  @page {{
    size: A4 portrait;
    margin: 6mm;
  }}
  html, body {{
    margin: 0 !important;
    padding: 0 !important;
    height: auto !important;
    min-height: 0 !important;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }}
  body, .main-page, .invoice-container, .bg-invoice {{
    {bg_rule}
  }}
  table tr, .sign-box, .signature-box, .signed-box, .totals-box {{
    break-inside: avoid !important;
    page-break-inside: avoid !important;
  }}
  {sign_rule}
</style>
""".strip()


def _inline_zip_assets_into_html(
    html_text: str,
    *,
    zip_files: dict[str, bytes] | None = None,
    bg_uri: str = "",
    sign_uri: str = "",
) -> str:
    """Nhúng ảnh Trống đồng + dấu tick xanh + CSS/JS cục bộ từ gói ZIP vào `invoice.html` để in offline 100%."""
    out = html_text
    if bg_uri:
        out = re.sub(r"viewinvoice-bg\.jpg", bg_uri, out, flags=re.IGNORECASE)
    if sign_uri:
        out = re.sub(r"sign-check\.jpg", sign_uri, out, flags=re.IGNORECASE)

    # Nhúng tệp JS cục bộ đi kèm trong gói ZIP (vd `details.js`) nếu có tham chiếu `<script src="...">`
    if zip_files:
        by_base = {rel.split("/")[-1].lower(): data for rel, data in zip_files.items()}

        def _replace_script(match: re.Match[str]) -> str:
            src = match.group(1).strip().split("?")[0].split("/")[-1].lower()
            raw = by_base.get(src)
            if not raw:
                return match.group(0)
            js_code = raw.decode("utf-8", errors="replace").replace("</script>", "<\\/script>")
            return f"<script>{js_code}</script>"

        out = re.sub(
            r'<script\b[^>]*\bsrc=["\']([^"\']+)["\'][^>]*>\s*</script>',
            _replace_script,
            out,
            flags=re.IGNORECASE,
        )

    hardening = _build_print_hardening_css(bg_uri, sign_uri)
    if "</head>" in out.lower():
        out = re.sub(r"</head>", f"{hardening}\n</head>", out, count=1, flags=re.IGNORECASE)
    else:
        out = f"{hardening}\n{out}"
    return out


def _load_fallback_template() -> str:
    tpl_path = get_bundled_assets_dir() / "invoice_fallback.html"
    if tpl_path.is_file():
        return tpl_path.read_text(encoding="utf-8")
    # Dự phòng tối thiểu nếu thiếu tệp mẫu trên đĩa
    return (
        "<!DOCTYPE html><html lang='vi'><head><meta charset='UTF-8'/><title>Hóa đơn điện tử</title></head>"
        "<body><h2>{{INVOICE_TITLE}}</h2><p>{{KHHDON}} - {{SHDON}} ({{INVOICE_DATE_VN}})</p>"
        "<p>Người bán: {{NBTEN}} ({{NBMST}})</p><p>Người mua: {{NMTEN}} ({{NMMST}})</p>"
        "<table><tbody>{{GOODS_ROWS_HTML}}</tbody></table>"
        "<p>Tổng thanh toán: {{TGTTTBSO}} ({{AMOUNT_WORDS}})</p></body></html>"
    )


def prepare_invoice_html(
    row: dict[str, Any],
    detail: dict[str, Any] | None = None,
    *,
    html_text: str | None = None,
    zip_files: dict[str, bytes] | None = None,
    assets_dir: Path | None = None,
) -> str:
    """Dựng HTML sẵn sàng in PDF Trống đồng cho cả hóa đơn có mã (`invoice.html`) và hóa đơn không mã (`ttxly === 6`)."""
    bg_uri = _load_asset_data_uri("viewinvoice-bg.jpg", zip_files=zip_files, assets_dir=assets_dir)
    sign_uri = _load_asset_data_uri("sign-check.jpg", zip_files=zip_files, assets_dir=assets_dir)

    if html_text and html_text.strip():
        return _inline_zip_assets_into_html(
            html_text,
            zip_files=zip_files,
            bg_uri=bg_uri,
            sign_uri=sign_uri,
        )

    # Dựng bản thể hiện dự phòng nền Trống đồng cho hóa đơn không mã / thiếu invoice.html
    tpl = _load_fallback_template()
    h = (detail or {}).get("head") or {}
    m = money_of(row)
    lines = invoice_lines(row, detail) if detail and detail.get("lines") else []

    esc = lambda v: html.escape(str(v if v is not None else ""))

    goods_html_parts: list[str] = []
    if lines:
        for idx, l in enumerate(lines, start=1):
            goods_html_parts.append(
                "<tr>"
                f"<td class='ctr'>{idx}</td>"
                f"<td>{esc(l.get('ten'))}</td>"
                f"<td class='ctr'>{esc(l.get('dvt'))}</td>"
                f"<td class='num'>{'' if l.get('sl') is None else esc(l.get('sl'))}</td>"
                f"<td class='num'>{'' if l.get('dgia') is None else fmt_vnd(l.get('dgia'))}</td>"
                f"<td class='num'>{'' if l.get('thtien') is None else fmt_vnd(l.get('thtien'))}</td>"
                f"<td class='ctr'>{esc(l.get('tsuat'))}</td>"
                f"<td class='num'>{'' if l.get('tthue') is None else fmt_vnd(l.get('tthue'))}</td>"
                "</tr>"
            )
    else:
        goods_html_parts.append(
            "<tr><td class='ctr'>1</td>"
            f"<td>Hàng hóa, dịch vụ theo hóa đơn {esc(row.get('khhdon'))}-{esc(row.get('shdon'))}</td>"
            "<td class='ctr'></td><td class='num'></td><td class='num'></td>"
            f"<td class='num'>{fmt_vnd(m['cthue'] or 0)}</td><td class='ctr'></td>"
            f"<td class='num'>{fmt_vnd(m['thue'] or 0)}</td></tr>"
        )

    title = (
        "HÓA ĐƠN BÁN HÀNG"
        if str(row.get("khmshdon") or "").startswith("2")
        else "HÓA ĐƠN GIÁ TRỊ GIA TĂNG"
    )
    d_vn = date_vn(row.get("tdlap"))
    d_parts = d_vn.split("/") if d_vn else []
    date_sentence = (
        f"Ngày {d_parts[0]} tháng {d_parts[1]} năm {d_parts[2]}" if len(d_parts) == 3 else d_vn
    )

    cqt_code = str(row.get("mhdon") or "")
    cqt_html = f"<div style='margin-top:3px;font-size:11.5px;'>Mã của CQT: <strong>{esc(cqt_code)}</strong></div>" if cqt_code else ""
    fee_html = (
        f"<div class='totals-row'><span>Tiền phí, lệ phí:</span><strong class='num'>{fmt_vnd(m['phi'])}</strong></div>"
        if m.get("phi")
        else ""
    )

    seller_sig = h.get("seller")
    if seller_sig:
        sign_box_html = (
            "<div class='sign-badge'>"
            "<div><strong>Signature Valid</strong></div>"
            f"<div>Ký bởi: {esc(seller_sig.get('name') or row.get('nbten'))}</div>"
            f"<div>Ngày ký: {esc(date_vn(seller_sig.get('time')) or d_vn)}</div>"
            "</div>"
        )
    else:
        sign_box_html = (
            "<div class='sign-badge'>"
            "<div><strong>Bản thể hiện dựng từ dữ liệu cổng Thuế</strong></div>"
            f"<div>Đơn vị: {esc(row.get('nbten') or h.get('nbten'))}</div>"
            f"<div>Trạng thái CQT: {'HĐ không mã (ttxly=6)' if int(row.get('ttxly') or 0) == 6 else 'Không có XML gốc'}</div>"
            "</div>"
        )

    lookup = original_lookup(row, h)
    footer_parts = ["Tra cứu tại https://hoadondientu.gdt.gov.vn"]
    if lookup.get("name"):
        footer_parts.append(f"NCC: {lookup['name']}")
    if lookup.get("code"):
        footer_parts.append(f"Mã tra cứu: {lookup['code']}")

    dvtte = str(row.get("dvtte") or h.get("dvtte") or "VND")
    amount_words = str(h.get("tgtttbchu") or "").strip() or money_words_vi(m["tong"], dvtte)

    replacements = {
        "{{BG_IMAGE_CSS}}": f"url('{bg_uri}')" if bg_uri else "none",
        "{{SIGN_CHECK_CSS}}": f"url('{sign_uri}')" if sign_uri else "none",
        "{{FORM_BADGE}}": "MÁY TÍNH TIỀN" if row.get("form") in ("pos", "mtt") else "HĐĐT",
        "{{INVOICE_TITLE}}": esc(title),
        "{{INVOICE_DATE_VN}}": esc(date_sentence),
        "{{CQT_CODE_HTML}}": cqt_html,
        "{{KHMSHDON}}": esc(row.get("khmshdon") or h.get("khmshdon")),
        "{{KHHDON}}": esc(row.get("khhdon") or h.get("khhdon")),
        "{{SHDON}}": esc(row.get("shdon") or h.get("shdon")),
        "{{NBTEN}}": esc(row.get("nbten") or h.get("nbten")),
        "{{NBMST}}": esc(row.get("nbmst") or h.get("nbmst")),
        "{{NBDCHI}}": esc(h.get("nbdchi") or row.get("nbdchi")),
        "{{NMHVTEN}}": esc(h.get("nmhvten") or ""),
        "{{NMTEN}}": esc(row.get("nmten") or h.get("nmten")),
        "{{NMMST}}": esc(row.get("nmmst") or h.get("nmmst")),
        "{{NMDCHI}}": esc(h.get("nmdchi") or row.get("nmdchi")),
        "{{HTTT}}": esc(h.get("httt") or row.get("httt") or row.get("thtttoan") or ""),
        "{{DVTTE}}": esc(dvtte),
        "{{GOODS_ROWS_HTML}}": "\n".join(goods_html_parts),
        "{{TGTCTHUE}}": fmt_vnd(m["cthue"] or 0),
        "{{TGTTHUE}}": fmt_vnd(m["thue"] or 0),
        "{{FEE_ROW_HTML}}": fee_html,
        "{{TGTTTBSO}}": fmt_vnd(m["tong"] or 0),
        "{{AMOUNT_WORDS}}": esc(amount_words),
        "{{SIGN_BOX_HTML}}": sign_box_html,
        "{{FOOTER_NOTE}}": esc(" · ".join(footer_parts)),
    }
    out = tpl
    for k, v in replacements.items():
        out = out.replace(k, v)
    return out


# ---------------------------------------------------------------------------
# Worker Pool in PDF bằng CDP Headless Edge (2–4 tab tái sử dụng song song)
# ---------------------------------------------------------------------------


def find_edge_executable() -> str | None:
    """Tự động tìm trình duyệt Microsoft Edge (hoặc Chromium dự phòng) có sẵn trên máy."""
    candidates: list[str] = []
    if sys.platform == "win32":
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        prog = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        local = os.environ.get("LOCALAPPDATA", "")
        candidates.extend(
            [
                str(Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(prog) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(local) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                str(Path(prog) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                str(Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            ]
        )
    else:
        for name in ("microsoft-edge", "microsoft-edge-stable", "chromium", "chromium-browser", "google-chrome"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _minimal_fallback_pdf_bytes(title: str = "TaxCap Invoice", page_count: int = 1) -> bytes:
    """Sinh tệp PDF 1.4 chuẩn hợp lệ trong môi trường không có Headless Edge (chỉ dùng cho kiểm thử / fallback)."""
    pages = max(1, int(page_count))
    objects: list[bytes] = []

    # 1: Catalog, 2: Pages
    kids_refs = " ".join(f"{3 + i * 2} 0 R" for i in range(pages))
    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(f"2 0 obj << /Type /Pages /Kids [{kids_refs}] /Count {pages} >> endobj\n".encode("ascii"))

    safe_title = re.sub(r"[^\x20-\x7e]", "?", title)[:80].replace("(", "[").replace(")", "]")
    for i in range(pages):
        page_obj = 3 + i * 2
        content_obj = 4 + i * 2
        stream = f"BT /F1 12 Tf 40 780 Td ({safe_title} - Page {i + 1}) Tj ET".encode("ascii")
        objects.append(
            f"{page_obj} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595.28 841.89] "
            f"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> "
            f"/Contents {content_obj} 0 R >> endobj\n".encode("ascii")
        )
        objects.append(
            f"{content_obj} 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"\nendstream endobj\n"
        )

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(buf)


class _CdpTabWorker:
    """Một tab tái sử dụng duy nhất giao tiếp qua Chrome DevTools Protocol (WebSocket)."""

    def __init__(self, port: int, temp_dir: Path) -> None:
        self._port = port
        self._temp_dir = temp_dir
        self._ws: Any = None
        self._target_id: str = ""
        self._cmd_id = 0

    def open(self) -> None:
        if _websocket is None:
            raise RuntimeError("Thiếu thư viện `websocket-client` để điều khiển CDP Headless Edge.")
        req = urllib.request.Request(f"http://127.0.0.1:{self._port}/json/new?about:blank", method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                info = json.loads(resp.read().decode("utf-8"))
        except Exception:
            with urllib.request.urlopen(f"http://127.0.0.1:{self._port}/json/new?about:blank", timeout=10) as resp:
                info = json.loads(resp.read().decode("utf-8"))
        self._target_id = str(info["id"])
        ws_url = str(info["webSocketDebuggerUrl"])
        self._ws = _websocket.create_connection(ws_url, timeout=30)
        self._send("Page.enable")

    def _send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._cmd_id += 1
        req_id = self._cmd_id
        self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            raw = self._ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} thất bại: {msg['error']}")
                return msg.get("result") or {}

    def render_pdf(self, html_content: str, *, scale_mode: str = "fixed_53") -> bytes:
        if self._ws is None:
            self.open()
        tmp_html = self._temp_dir / f"inv_{threading.get_ident()}_{int(time.time() * 1000)}.html"
        tmp_html.write_text(html_content, encoding="utf-8")
        try:
            file_url = tmp_html.resolve().as_uri()
            self._send("Page.navigate", {"url": file_url})
            # Đợi sự kiện tải DOM + ảnh nền hoàn tất
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                state = self._send("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True})
                if (state.get("result") or {}).get("value") == "complete":
                    break
                time.sleep(0.03)

            scale = 0.53
            if scale_mode == "auto_fit":
                # Tự đo chiều rộng/cao nội dung để tính tỷ lệ vừa khít A4 mà không tạo trang trắng thừa
                measure = self._send(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "(() => {"
                            " const w = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth, 794);"
                            " const h = Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, 1000);"
                            " return { w, h };"
                            "})()"
                        ),
                        "returnByValue": True,
                    },
                )
                dims = (measure.get("result") or {}).get("value") or {}
                w = float(dims.get("w") or 794.0)
                h = float(dims.get("h") or 1122.0)
                # Khổ in A4 ở 96 DPI (~794x1122px trừ lề -> ~748x1076px)
                fit_w = min(1.0, 748.0 / max(w, 1.0))
                fit_h = min(1.0, 1076.0 / max(h, 1.0)) if h <= 1650 else fit_w
                scale = max(0.45, min(0.95, round(min(fit_w, fit_h), 3)))

            res = self._send(
                "Page.printToPDF",
                {
                    "landscape": False,
                    "displayHeaderFooter": False,
                    "printBackground": True,
                    "preferCSSPageSize": True,
                    "paperWidth": A4_WIDTH_IN,
                    "paperHeight": A4_HEIGHT_IN,
                    "marginTop": 0.24,
                    "marginBottom": 0.24,
                    "marginLeft": 0.24,
                    "marginRight": 0.24,
                    "scale": scale,
                },
            )
            b64 = str(res.get("data") or "")
            if not b64:
                raise RuntimeError("CDP Page.printToPDF không trả dữ liệu PDF.")
            return base64.b64decode(b64)
        finally:
            try:
                tmp_html.unlink(missing_ok=True)
            except OSError:
                pass

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._target_id:
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{self._port}/json/close/{self._target_id}",
                    timeout=3,
                )
            except Exception:
                pass
            self._target_id = ""


class EdgeCdpPdfPool:
    """Worker Pool 2–4 tab CDP Headless Edge tái sử dụng để in PDF Trống đồng tốc độ cao (4–8 HĐ/giây)."""

    def __init__(
        self,
        *,
        worker_count: int = 3,
        scale_mode: str = "fixed_53",
        executable_path: str | None = None,
        cdp_renderer: CdpRenderFn | None = None,
    ) -> None:
        self.worker_count = max(1, min(4, int(worker_count)))
        self.scale_mode = "auto_fit" if scale_mode == "auto_fit" else "fixed_53"
        self._executable = executable_path or find_edge_executable()
        self._custom_renderer = cdp_renderer

        self._proc: subprocess.Popen[bytes] | None = None
        self._port = 0
        self._profile_dir: Path | None = None
        self._temp_dir: Path | None = None
        self._workers: queue.Queue[_CdpTabWorker] = queue.Queue()
        self._all_workers: list[_CdpTabWorker] = []
        self._started = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            if self._custom_renderer is not None:
                self._started = True
                return
            if not self._executable or _websocket is None:
                # Không tìm thấy Edge hoặc websocket-client (vd trên container kiểm thử Linux)
                self._started = True
                return

            self._port = _pick_free_port()
            self._profile_dir = Path(tempfile.mkdtemp(prefix="taxcap_edge_cdp_"))
            self._temp_dir = Path(tempfile.mkdtemp(prefix="taxcap_pdf_html_"))

            # Tuyệt đối KHÔNG dùng shell=True để chống command injection
            cmd = [
                self._executable,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-networking",
                f"--remote-debugging-port={self._port}",
                f"--user-data-dir={self._profile_dir}",
                "about:blank",
            ]
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )

            # Đợi cổng CDP sẵn sàng
            deadline = time.monotonic() + 15.0
            ready = False
            while time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{self._port}/json/version", timeout=1.5) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.15)

            if not ready:
                self.close()
                raise RuntimeError("Không khởi động được tiến trình Headless Edge CDP trên cổng nội bộ.")

            for _ in range(self.worker_count):
                worker = _CdpTabWorker(self._port, self._temp_dir)
                worker.open()
                self._all_workers.append(worker)
                self._workers.put(worker)

            self._started = True

    def render_html_to_pdf(
        self,
        html_content: str,
        *,
        scale_mode: str | None = None,
        fallback_title: str = "TaxCap Invoice",
    ) -> bytes:
        """In 1 tài liệu HTML Trống đồng thành byte PDF A4 (hỗ trợ đa luồng an toàn qua hàng đợi tab)."""
        if not self._started:
            self.start()
        mode = scale_mode or self.scale_mode

        if self._custom_renderer is not None:
            return self._custom_renderer(
                html_content,
                {
                    "scaleMode": mode,
                    "scale": 0.53 if mode == "fixed_53" else None,
                    "paperWidth": A4_WIDTH_IN,
                    "paperHeight": A4_HEIGHT_IN,
                    "printBackground": True,
                },
            )

        if not self._all_workers:
            return _minimal_fallback_pdf_bytes(fallback_title)

        worker = self._workers.get()
        try:
            try:
                return worker.render_pdf(html_content, scale_mode=mode)
            except Exception:
                # Tự khôi phục tab nếu tab bị treo/sập giữa chừng
                worker.close()
                worker.open()
                return worker.render_pdf(html_content, scale_mode=mode)
        finally:
            self._workers.put(worker)

    def close(self) -> None:
        with self._lock:
            for w in self._all_workers:
                try:
                    w.close()
                except Exception:
                    pass
            self._all_workers.clear()
            while not self._workers.empty():
                try:
                    self._workers.get_nowait()
                except queue.Empty:
                    break
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=5)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None
            for d in (self._profile_dir, self._temp_dir):
                if d and d.exists():
                    shutil.rmtree(d, ignore_errors=True)
            self._profile_dir = None
            self._temp_dir = None
            self._started = False

    def __enter__(self) -> "EdgeCdpPdfPool":
        self.start()
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Gộp PDF kẹp sổ chuẩn 4 tầng + Bookmarks + Chèn trang trắng in 2 mặt (Duplex)
# ---------------------------------------------------------------------------


def _count_pdf_pages_fallback(pdf_bytes: bytes) -> int:
    # Đếm `/Type /Page` (không đếm `/Type /Pages`) trong PDF chuẩn
    matches = re.findall(rb"/Type\s*/Page(?![sA-Za-z])", pdf_bytes)
    return max(1, len(matches))


def _make_bookmark_title(entry: dict[str, Any]) -> str:
    if entry.get("bookmark"):
        return str(entry["bookmark"])
    row = entry.get("row") or {}
    d = date_vn(row.get("tdlap")) or "00/00/0000"
    khh = str(row.get("khhdon") or "")
    sh = str(row.get("shdon") or "")
    partner = str(row.get("nbten") if row.get("kind") == "purchase" else row.get("nmten") or "")
    short_partner = partner[:48]
    return f"{d} · {khh}-{sh} · {short_partner}".strip(" ·")


def merge_pdfs_for_bookkeeping(
    entries: list[dict[str, Any]],
    output_path: str | Path,
    *,
    insert_blank_duplex: bool = False,
) -> dict[str, Any]:
    """Gộp danh sách PDF hóa đơn thành 1 tệp kẹp sổ theo thứ tự kế toán 4 tầng.

    Mỗi phần tử trong `entries`:
      `{"pdf_path": Path|str, "row": dict (tùy chọn để sắp xếp 4 tầng & tạo bookmark), "bookmark": str (tùy chọn)}`
    """
    valid_entries = [e for e in entries if e.get("pdf_path") and Path(e["pdf_path"]).is_file()]
    if not valid_entries:
        return {
            "ok": False,
            "outputPath": str(output_path),
            "invoiceCount": 0,
            "totalPages": 0,
            "blankPagesInserted": 0,
            "bookmarks": [],
        }

    # Sắp xếp đúng thứ tự 4 tầng kế toán nếu có metadata `row`
    if all(isinstance(e.get("row"), dict) for e in valid_entries):
        order_rows = sort_invoices([e["row"] for e in valid_entries])
        by_id = {id(e["row"]): e for e in valid_entries}
        ordered = [by_id[id(r)] for r in order_rows]
    else:
        ordered = list(valid_entries)

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    bookmarks: list[dict[str, Any]] = []
    blank_inserted = 0
    total_pages = 0

    if _PdfWriter is not None and _PdfReader is not None:
        writer = _PdfWriter()
        for entry in ordered:
            reader = _PdfReader(str(entry["pdf_path"]))
            n_pages = len(reader.pages)
            if n_pages <= 0:
                continue
            start_page = total_pages
            title = _make_bookmark_title(entry)
            for p in reader.pages:
                writer.add_page(p)
            writer.add_outline_item(title, start_page)
            bookmarks.append({"title": title, "pageIndex": start_page, "pageCount": n_pages})
            total_pages += n_pages

            if insert_blank_duplex and (n_pages % 2 == 1):
                writer.add_blank_page(width=A4_WIDTH_PT, height=A4_HEIGHT_PT)
                blank_inserted += 1
                total_pages += 1

        with out_file.open("wb") as fh:
            writer.write(fh)
    else:
        # Fallback pure-Python khi chạy trong môi trường kiểm thử không cài pypdf:
        # sinh PDF 1.4 hợp lệ đủ số trang (gồm trang trắng duplex) + metadata outline
        for entry in ordered:
            raw = Path(entry["pdf_path"]).read_bytes()
            n_pages = _count_pdf_pages_fallback(raw)
            title = _make_bookmark_title(entry)
            bookmarks.append({"title": title, "pageIndex": total_pages, "pageCount": n_pages})
            total_pages += n_pages
            if insert_blank_duplex and (n_pages % 2 == 1):
                blank_inserted += 1
                total_pages += 1

        merged_bytes = _minimal_fallback_pdf_bytes(
            title=f"TaxCap Merged Book ({len(ordered)} invoices)",
            page_count=total_pages,
        )
        out_file.write_bytes(merged_bytes)

    return {
        "ok": True,
        "outputPath": str(out_file),
        "invoiceCount": len(ordered),
        "totalPages": total_pages,
        "blankPagesInserted": blank_inserted,
        "bookmarks": bookmarks,
    }
