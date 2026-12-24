"""Bộ giải Captcha cục bộ 100% cho TaxCap Desktop (không gửi ảnh ra ngoài).

- `svg_solver`: Tầng 1 (so khớp hình học `svg_captcha_templates.json`) + Tầng 2 (chữ ký M/Q/Z `bang_svg.json`)
  chuyên cho cổng Hóa đơn điện tử (`hoadondientu.gdt.gov.vn`), độ trễ < 5ms.
- `onnx_solver`: Bộ giải ảnh PNG/JPEG bằng `ddddocr_old.onnx` + `charset.json` (chuẩn Pillow LANCZOS + CTC greedy)
  chuyên cho DichVuCong, ThueDienTu và dự phòng Tầng 3 cho HDDT.
"""

from core.captcha.onnx_solver import OnnxCaptchaSolver, decode_ctc, postprocess_captcha
from core.captcha.svg_solver import SvgCaptchaSolver, solve_hddt_svg

__all__ = [
    "SvgCaptchaSolver",
    "solve_hddt_svg",
    "OnnxCaptchaSolver",
    "decode_ctc",
    "postprocess_captcha",
]
