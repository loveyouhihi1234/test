"""Bộ giải Captcha ảnh PNG/JPEG bằng ONNX cục bộ (`ddddocr_old.onnx` + `charset.json`).

Chuyển đổi 1-1 từ `tien_ich_png.js` và `offscreen.js`:
- Tiền xử lý chuẩn Pillow 12.x (`ddddocr 1.6.1`):
  + Ghép alpha lên nền trắng (`nen_trang`) với `tracuunnt`, `gdt_ntl`, `einvoice_vn`, `hddt`.
  + Nền đen đảo màu (`nen_den_dao`) với `ngogiaphat`.
  + Cắt sát chữ (`cat_sat_chu`) với `hddt_tgdd`.
  + Đổi kích thước bằng `Image.Resampling.LANCZOS` về chiều cao `H = 64`, `W = max(1, floor(w * (64 / h)))`.
  + Chuyển ảnh xám `"L"` chuẩn L24 `(R*19595 + G*38470 + B*7471 + 0x8000) >> 16`.
  + Tạo tensor `float32` kích thước `[1, 1, 64, W]` bằng phép chia `gray / 255.0` (đúng `taoTensor` gốc).
- Giải mã CTC tham lam (`decode_ctc`): bỏ blank index `0` và gộp ký tự lặp liên tiếp.
- Hậu xử lý (`postprocess_captcha`) chuẩn theo từng cổng thuế/ngân hàng (`dichvucong`, `thuedientu`, `hddt`, ...).
"""

from __future__ import annotations

import io
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from core.config import get_assets_dir, get_bundled_assets_dir

WHITE_BG_PORTALS = {"tracuunnt", "gdt_ntl", "einvoice_vn", "hddt"}


def compute_resized_width(width: int, height: int, target_height: int = 64) -> int:
    """Tính chiều rộng sau khi scale giữ nguyên tỷ lệ về chiều cao 64px (`Math.max(1, Math.floor(w * (64 / h)))`)."""
    if width <= 0 or height <= 0:
        return 1
    return max(1, int(math.floor(width * (target_height / float(height)))))


def rgba_to_l24_gray(r: int, g: int, b: int) -> int:
    """Công thức xám L24 khớp 100% Pillow `.convert('L')` và `xamNhuPillow`."""
    return (int(r) * 19595 + int(g) * 38470 + int(b) * 7471 + 0x8000) >> 16


def normalize_gray_to_float(gray_values: Sequence[int]) -> list[float]:
    """Chuẩn hóa pixel xám [0..255] sang float [0.0..1.0] khớp 100% `taoTensor` trong `tien_ich_png.js`."""
    return [float(v) / 255.0 for v in gray_values]


def decode_ctc(logits: Sequence[float] | Any, dims: Sequence[int], charset: Sequence[str]) -> str:
    """Giải mã CTC greedy khớp 100% `QltPng.giaiCTC` trong `tien_ich_png.js`."""
    if not dims:
        return ""
    if len(dims) == 3:
        if dims[1] == 1:
            steps = int(dims[0])
            classes = int(dims[2])
        else:
            steps = int(dims[1])
            classes = int(dims[2])
    elif len(dims) == 2:
        steps = int(dims[0])
        classes = int(dims[1])
    else:
        return ""

    if steps <= 0 or classes <= 0:
        return ""

    # Chuyển về mảng 1 chiều phẳng nếu là numpy array hoặc nested list
    flat: Sequence[float]
    if hasattr(logits, "reshape"):
        flat = logits.reshape(-1)
    else:
        flat = logits

    out: list[str] = []
    prev_idx: int | None = None
    charset_len = len(charset)

    for t in range(steps):
        base = t * classes
        best_idx = 0
        best_val = float(flat[base])
        for c in range(1, classes):
            val = float(flat[base + c])
            if val > best_val:
                best_val = val
                best_idx = c
        if best_idx != prev_idx:
            if best_idx != 0 and 0 <= best_idx < charset_len:
                out.append(str(charset[best_idx]))
        prev_idx = best_idx

    return "".join(out)


def postprocess_captcha(portal: str, raw_text: str) -> str:
    """Hậu xử lý chuỗi OCR chuẩn theo từng cổng (chuyển đổi 1-1 `QltPng.hauXuLy`)."""
    cong = str(portal or "").strip().lower()
    s = str(raw_text or "")
    if cong == "tracuunnt":
        return s.lower().strip()

    alnum = re.sub(r"[^A-Za-z0-9]+", "", s)
    if cong == "hddt":
        return alnum.upper() if 4 <= len(alnum) <= 8 else ""
    if cong == "bhxh":
        return alnum.upper() if len(alnum) == 5 else ""
    if cong in ("so4", "so6"):
        digits = re.sub(r"[^0-9]+", "", s)
        target_len = 4 if cong == "so4" else 6
        return digits if len(digits) == target_len else ""
    if cong == "nh_thuong5":
        return alnum.lower() if len(alnum) == 5 else ""
    if cong == "nh_hoa5":
        return alnum.upper() if len(alnum) == 5 else ""
    if cong == "vpbank":
        return alnum if len(alnum) == 6 else ""
    if cong == "vdsg":
        return alnum.upper() if 4 <= len(alnum) <= 6 else ""
    if cong == "smartsign":
        return alnum.lower() if 4 <= len(alnum) <= 6 else ""
    if cong in ("spv_shopee", "vninvoice_v50"):
        return alnum if len(alnum) == 6 else ""
    if cong == "ngogiaphat":
        return alnum.lower() if len(alnum) == 5 else ""
    if cong == "einvoice_vn":
        letters = re.sub(r"[^A-Za-z]+", "", s).upper()
        return letters if len(letters) == 4 else ""
    if cong == "hddt_tgdd":
        return alnum.upper() if len(alnum) == 6 else ""
    if cong == "vnpt_invoice":
        return alnum if len(alnum) == 4 else ""
    if cong == "dvcqg":
        return alnum.lower() if 5 <= len(alnum) <= 7 else ""
    if cong == "canhan":
        return alnum.upper() if len(alnum) == 5 else ""
    if cong == "gdt_ntl":
        return alnum if len(alnum) == 5 else ""
    if cong == "dvc_bhxh":
        return alnum.upper() if len(alnum) == 4 else ""

    # Mặc định cho dichvucong / thuedientu / các cổng 5 ký tự chuẩn
    return alnum if len(alnum) == 5 else ""


class OnnxCaptchaSolver:
    """Bộ giải Captcha ảnh cục bộ bằng ONNX Runtime (`ddddocr_old.onnx`).

    Nếu người dùng chưa nạp tệp `.onnx` hoặc môi trường thiếu `onnxruntime`/`Pillow`/`numpy`,
    bộ giải trả về kết quả lỗi rõ ràng (`missing_model` / `missing_runtime`) để hệ thống
    tự động chuyển mượt sang Lớp 2 (WebView2) mà không bao giờ sập ứng dụng.
    """

    def __init__(
        self,
        model_path: str | Path | None = None,
        charset_path: str | Path | None = None,
    ) -> None:
        self._explicit_model_path = Path(model_path) if model_path else None
        bundled = get_bundled_assets_dir()
        self.charset_path = Path(charset_path) if charset_path else (bundled / "charset.json")
        self._charset: list[str] | None = None
        self._session: Any = None
        self._loaded_model_path: Path | None = None
        self._lock = threading.RLock()

    def resolve_model_path(self, custom_path: str = "") -> Path:
        """Tìm tệp `ddddocr_old.onnx` theo thứ tự: cấu hình người dùng -> explicit -> %APPDATA%/assets -> bundled/assets."""
        cleaned = str(custom_path or "").strip()
        if cleaned:
            p = Path(cleaned).expanduser()
            if p.is_file():
                return p
        if self._explicit_model_path and self._explicit_model_path.is_file():
            return self._explicit_model_path
        user_default = get_assets_dir() / "ddddocr_old.onnx"
        if user_default.is_file():
            return user_default
        bundled_default = get_bundled_assets_dir() / "ddddocr_old.onnx"
        if bundled_default.is_file():
            return bundled_default
        return Path(cleaned) if cleaned else user_default

    @property
    def charset(self) -> list[str]:
        if self._charset is None:
            if self.charset_path.is_file():
                self._charset = json.loads(self.charset_path.read_text(encoding="utf-8"))
            else:
                self._charset = []
        return self._charset

    @staticmethod
    def _check_runtime_packages() -> dict[str, bool]:
        status = {"pillow": False, "numpy": False, "onnxruntime": False}
        for key, mod in (("pillow", "PIL"), ("numpy", "numpy"), ("onnxruntime", "onnxruntime")):
            try:
                __import__(mod)
                status[key] = True
            except Exception:
                status[key] = False
        return status

    def get_status(self, custom_model_path: str = "") -> dict[str, Any]:
        resolved = self.resolve_model_path(custom_model_path)
        pkgs = self._check_runtime_packages()
        model_ready = resolved.is_file()
        charset_ready = len(self.charset) > 0
        runtime_ready = all(pkgs.values())
        return {
            "ready": model_ready and charset_ready and runtime_ready,
            "modelReady": model_ready,
            "modelPath": str(resolved) if model_ready else str(custom_model_path or ""),
            "charsetReady": charset_ready,
            "charsetLength": len(self.charset),
            "runtimeReady": runtime_ready,
            "packages": pkgs,
        }

    def _get_session(self, model_path: Path) -> Any:
        with self._lock:
            if self._session is not None and self._loaded_model_path == model_path:
                return self._session
            import onnxruntime as ort  # type: ignore

            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            self._session = ort.InferenceSession(
                str(model_path),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            self._loaded_model_path = model_path
            return self._session

    def preprocess_image_bytes(self, image_bytes: bytes, portal: str = "dichvucong") -> tuple[Any, int, int]:
        """Tiền xử lý ảnh PNG/JPEG bằng Pillow LANCZOS -> tensor `[1, 1, 64, W]` chuẩn `ddddocr_old.onnx`."""
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore

        cong = str(portal or "").strip().lower()
        img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")

        if cong == "hddt_tgdd":
            img = self._tight_crop_rgba(img, threshold=140, pad_y=3, pad_x=6)

        if cong in WHITE_BG_PORTALS:
            white = Image.new("RGBA", img.size, (255, 255, 255, 255))
            img = Image.alpha_composite(white, img)
        elif cong == "ngogiaphat":
            arr = np.asarray(img, dtype=np.uint16)
            alpha = arr[:, :, 3:4]
            inv_rgb = (65025 - arr[:, :, :3] * alpha) // 255
            out = np.empty_like(arr, dtype=np.uint8)
            out[:, :, :3] = np.clip(inv_rgb, 0, 255).astype(np.uint8)
            out[:, :, 3] = 255
            img = Image.fromarray(out, mode="RGBA")

        target_w = compute_resized_width(img.width, img.height, target_height=64)
        resized = img.resize((target_w, 64), Image.Resampling.LANCZOS)
        gray = resized.convert("L")
        tensor = (np.asarray(gray, dtype=np.float32) / 255.0).reshape(1, 1, 64, target_w)
        return tensor, target_w, 64

    @staticmethod
    def _tight_crop_rgba(img: Any, threshold: int = 140, pad_y: int = 3, pad_x: int = 6) -> Any:
        import numpy as np  # type: ignore

        arr = np.asarray(img, dtype=np.float32)
        luma = (arr[:, :, 0] * 299.0 + arr[:, :, 1] * 587.0 + arr[:, :, 2] * 114.0) / 1000.0
        ys, xs = np.where(luma < threshold)
        if ys.size == 0 or xs.size == 0:
            return img
        x0 = max(int(xs.min()) - pad_x, 0)
        y0 = max(int(ys.min()) - pad_y, 0)
        x1 = min(int(xs.max()) + pad_x + 1, img.width)
        y1 = min(int(ys.max()) + pad_y + 1, img.height)
        return img.crop((x0, y0, x1, y1))

    def solve_bytes(
        self,
        image_bytes: bytes,
        portal: str = "dichvucong",
        custom_model_path: str = "",
    ) -> dict[str, Any]:
        """Giải ảnh Captcha PNG/JPEG cục bộ bằng ONNX Runtime."""
        if not image_bytes:
            return {
                "ok": False,
                "text": "",
                "rawText": "",
                "code": "empty_image",
                "reason": "Dữ liệu ảnh Captcha rỗng.",
            }

        model_path = self.resolve_model_path(custom_model_path)
        if not model_path.is_file():
            return {
                "ok": False,
                "text": "",
                "rawText": "",
                "code": "missing_model",
                "reason": "Chưa nạp tệp mô hình ddddocr_old.onnx (vào Cài đặt để chọn tệp hoặc đăng nhập qua WebView2).",
            }

        pkgs = self._check_runtime_packages()
        if not all(pkgs.values()):
            missing = [k for k, ok in pkgs.items() if not ok]
            return {
                "ok": False,
                "text": "",
                "rawText": "",
                "code": "missing_runtime",
                "reason": f"Thiếu thư viện Python xử lý ONNX: {', '.join(missing)}.",
            }

        if not self.charset:
            return {
                "ok": False,
                "text": "",
                "rawText": "",
                "code": "missing_charset",
                "reason": "Thiếu bảng ký tự charset.json.",
            }

        t0 = time.perf_counter()
        try:
            tensor, width, height = self.preprocess_image_bytes(image_bytes, portal=portal)
            session = self._get_session(model_path)
            input_name = session.get_inputs()[0].name
            outputs = session.run(None, {input_name: tensor})
            logits = outputs[0]
            raw_text = decode_ctc(logits, logits.shape, self.charset)
            cleaned = postprocess_captcha(portal, raw_text)
            latency_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
            return {
                "ok": bool(cleaned),
                "text": cleaned,
                "rawText": raw_text,
                "source": "onnx-local",
                "width": width,
                "height": height,
                "latencyMs": latency_ms,
                "code": "ok" if cleaned else "postprocess_rejected",
                "reason": "" if cleaned else f"Kết quả OCR '{raw_text}' không khớp định dạng cổng {portal}.",
            }
        except Exception as err:
            return {
                "ok": False,
                "text": "",
                "rawText": "",
                "code": "inference_error",
                "reason": f"Lỗi chạy ONNX cục bộ: {err}",
            }
