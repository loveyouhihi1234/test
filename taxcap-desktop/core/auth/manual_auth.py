"""Lớp 3 xác thực (Dự phòng cho kế toán chuyên sâu): nhập tay JWT Bearer Token hoặc Cookie header.

Quy tắc bảo mật:
- Tách sạch tiền tố `Bearer ` / `Cookie:`, kiểm tra chặt ký tự điều khiển (chống Header Injection).
- Xác thực cấu trúc JWT 3 đoạn và kiểm tra hạn sử dụng `exp` trước khi nhận phiên.
- Phiên thủ công CHỈ được lưu trong RAM (`SessionStore`), tuyệt đối không ghi xuống đĩa.
"""

from __future__ import annotations

import re
import time
from typing import Any

from core.auth.session_store import PortalSession, SessionStore, parse_jwt_claims
from core.license.manager import normalize_mst

_CONTROL_CHAR_RE = re.compile(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_COOKIE_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def parse_manual_jwt(raw_jwt: str, *, allow_expired: bool = False, now_ms: int | None = None) -> dict[str, Any]:
    """Chuẩn hóa và xác thực chuỗi JWT Bearer do người dùng dán tay."""
    text = str(raw_jwt or "").strip()
    if not text:
        raise ValueError("JWT Bearer Token đang trống.")
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    if _CONTROL_CHAR_RE.search(text):
        raise ValueError("JWT chứa ký tự xuống dòng hoặc ký tự điều khiển không hợp lệ.")

    claims = parse_jwt_claims(text)
    raw_exp = claims.get("exp")
    exp_ms = 0
    if isinstance(raw_exp, (int, float)) and raw_exp > 0:
        exp_ms = int(raw_exp * 1000) if raw_exp < 10_000_000_000 else int(raw_exp)

    current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    if exp_ms > 0 and not allow_expired and current_ms >= exp_ms:
        raise ValueError("JWT đã hết hạn sử dụng. Vui lòng lấy token mới từ trình duyệt hoặc đăng nhập lại.")

    account_label = str(
        claims.get("username")
        or claims.get("sub")
        or claims.get("taxCode")
        or ""
    ).strip()
    return {
        "token": text,
        "expMs": exp_ms,
        "accountLabel": account_label,
        "claims": claims,
    }


def parse_manual_cookie_header(raw_cookie: str) -> dict[str, str]:
    """Phân tích chuỗi `Cookie: k1=v1; k2=v2` thành từ điển an toàn (chống Header Injection)."""
    text = str(raw_cookie or "").strip()
    if not text:
        raise ValueError("Chuỗi Cookie đang trống.")
    if _CONTROL_CHAR_RE.search(text):
        raise ValueError("Chuỗi Cookie chứa ký tự xuống dòng hoặc ký tự điều khiển không hợp lệ.")
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()

    cookies: dict[str, str] = {}
    for segment in text.split(";"):
        part = segment.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError("Định dạng Cookie không hợp lệ (mỗi cặp phải có dạng ten=gia_tri).")
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not _COOKIE_NAME_RE.match(name):
            raise ValueError(f"Tên cookie không hợp lệ: {name!r}")
        cookies[name] = value

    if not cookies:
        raise ValueError("Không tìm thấy cặp Cookie hợp lệ nào.")
    return cookies


def apply_manual_session(
    store: SessionStore,
    mst: str,
    *,
    hddt_jwt: str = "",
    dvc_cookie: str = "",
    allow_expired_jwt: bool = False,
) -> dict[str, Any]:
    """Áp dụng phiên Lớp 3 (JWT HDDT và/hoặc Cookie DVC) vào RAM `SessionStore`."""
    norm_mst = normalize_mst(mst)
    if not norm_mst:
        return {"ok": False, "message": "Mã số thuế không hợp lệ."}

    raw_jwt = str(hddt_jwt or "").strip()
    raw_cookie = str(dvc_cookie or "").strip()
    if not raw_jwt and not raw_cookie:
        return {"ok": False, "message": "Vui lòng nhập ít nhất JWT HDDT hoặc chuỗi Cookie DVC."}

    applied_portals: list[str] = []
    sessions_public: dict[str, Any] = {}

    if raw_jwt:
        try:
            parsed_jwt = parse_manual_jwt(raw_jwt, allow_expired=allow_expired_jwt)
        except ValueError as err:
            return {"ok": False, "message": f"JWT HDDT không hợp lệ: {err}"}

        hddt_session = PortalSession(
            mst=norm_mst,
            portal="hddt",
            layer=3,
            jwt_token=parsed_jwt["token"],
            jwt_exp_ms=parsed_jwt["expMs"],
            cookies={"jwt": parsed_jwt["token"]},
            account_label=parsed_jwt["accountLabel"] or norm_mst,
        )
        store.set_session(hddt_session)
        applied_portals.append("hddt")
        sessions_public["hddt"] = hddt_session.to_public_dict()

    if raw_cookie:
        try:
            cookies = parse_manual_cookie_header(raw_cookie)
        except ValueError as err:
            return {"ok": False, "message": f"Cookie DVC không hợp lệ: {err}"}

        dvc_session = PortalSession(
            mst=norm_mst,
            portal="dvc",
            layer=3,
            cookies=cookies,
            csrf_token=cookies.get("XSRF-TOKEN", ""),
            account_label=norm_mst,
        )
        store.set_session(dvc_session)
        applied_portals.append("dvc")
        sessions_public["dvc"] = dvc_session.to_public_dict()

    return {
        "ok": True,
        "mst": norm_mst,
        "appliedPortals": applied_portals,
        "sessions": sessions_public,
        "message": (
            f"Đã nạp phiên tạm Lớp 3 trên RAM cho MST {norm_mst} "
            f"({', '.join(p.upper() for p in applied_portals)}). Phiên sẽ tự xóa khi đóng ứng dụng."
        ),
    }
