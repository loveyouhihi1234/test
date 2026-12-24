"""Hệ thống xác thực 3 lớp cho TaxCap Desktop:
- Lớp 1 (`api_auth`): Đăng nhập API thuần + giải Captcha cục bộ (SVG / ONNX), chạy ngầm tốc độ cao.
- Lớp 2 (`webview_auth`): Cửa sổ Edge WebView2 riêng từng MST cho VNeID / OTP, trích xuất HttpOnly Cookies.
- Lớp 3 (`manual_auth`): Nhập tay JWT Bearer Token / Cookie header, giữ 100% trong RAM (`SessionStore`).
"""

from core.auth.auth_manager import AuthManager
from core.auth.manual_auth import (
    apply_manual_session,
    parse_manual_cookie_header,
    parse_manual_jwt,
)
from core.auth.session_store import PortalSession, SessionStore, parse_jwt_claims

__all__ = [
    "AuthManager",
    "PortalSession",
    "SessionStore",
    "parse_jwt_claims",
    "parse_manual_jwt",
    "parse_manual_cookie_header",
    "apply_manual_session",
]
