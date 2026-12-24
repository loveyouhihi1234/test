"""Kho lưu phiên đăng nhập THUẦN RAM (`SessionStore`) an toàn đa luồng cho TaxCap Desktop.

Nguyên tắc bảo mật bắt buộc:
- JWT Bearer Token, Cookies (kể cả HttpOnly trích từ WebView2) và CSRF Token CHỈ lưu trên RAM trong suốt
  phiên chạy ứng dụng, tuyệt đối không ghi ra SQLite hay tệp nhật ký.
- Mọi `__repr__` và `to_public_dict()` đều che hoàn toàn giá trị bí mật để không lộ qua log hoặc IPC Bridge.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from core.license.manager import normalize_mst

VALID_PORTALS = ("hddt", "dvc", "tdt")
_JWT_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CONTROL_CHAR_RE = re.compile(r"[\r\n\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def parse_jwt_claims(token: str) -> dict[str, Any]:
    """Đọc payload JSON của chuỗi JWT 3 đoạn mà không cần gọi mạng (chỉ kiểm tra cấu trúc & hạn dùng)."""
    cleaned = str(token or "").strip()
    if not cleaned or _CONTROL_CHAR_RE.search(cleaned):
        raise ValueError("Chuỗi JWT chứa ký tự điều khiển không hợp lệ.")

    parts = cleaned.split(".")
    if len(parts) != 3 or not all(p and _JWT_SEGMENT_RE.match(p) for p in parts):
        raise ValueError("JWT không đúng định dạng chuẩn 3 đoạn (header.payload.signature).")

    payload_b64 = parts[1]
    padding = "=" * ((4 - len(payload_b64) % 4) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8")
        claims = json.loads(decoded)
    except Exception as err:
        raise ValueError("Không giải mã được phần payload của JWT.") from err

    if not isinstance(claims, dict):
        raise ValueError("Payload JWT phải là một đối tượng JSON hợp lệ.")
    return claims


@dataclass
class PortalSession:
    """Phiên đăng nhập đang hoạt động trên RAM cho một cặp `(mst, portal)`."""

    mst: str
    portal: str
    layer: int  # 1: API+Captcha, 2: WebView2, 3: Manual JWT/Cookie
    jwt_token: str = ""
    jwt_exp_ms: int = 0
    cookies: dict[str, str] = field(default_factory=dict)
    csrf_token: str = ""
    csrf_header: str = "X-XSRF-TOKEN"
    account_label: str = ""
    updated_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def __repr__(self) -> str:
        return (
            f"PortalSession(mst={self.mst!r}, portal={self.portal!r}, layer={self.layer}, "
            f"has_jwt={bool(self.jwt_token)}, cookie_count={len(self.cookies)}, "
            f"jwt_exp_ms={self.jwt_exp_ms})"
        )

    def is_expired(self, now_ms: int | None = None, skew_ms: int = 60_000) -> bool:
        if self.jwt_exp_ms <= 0:
            return False
        current = int(time.time() * 1000) if now_ms is None else int(now_ms)
        return current >= (self.jwt_exp_ms - skew_ms)

    def is_usable(self, now_ms: int | None = None) -> bool:
        if self.portal == "hddt":
            has_auth = bool(self.jwt_token) or bool(self.cookies.get("jwt"))
            return has_auth and not self.is_expired(now_ms=now_ms)
        return len(self.cookies) > 0

    def to_public_dict(self, now_ms: int | None = None) -> dict[str, Any]:
        """Trả metadata an toàn cho giao diện React (TUYỆT ĐỐI không chứa token/cookie thô)."""
        expired = self.is_expired(now_ms=now_ms)
        usable = self.is_usable(now_ms=now_ms)
        return {
            "mst": self.mst,
            "portal": self.portal,
            "layer": self.layer,
            "authenticated": usable,
            "expired": expired,
            "hasJwt": bool(self.jwt_token),
            "cookieCount": len(self.cookies),
            "expiresAtMs": self.jwt_exp_ms,
            "updatedAtMs": self.updated_at_ms,
            "accountLabel": self.account_label,
        }


class SessionStore:
    """Kho phiên đăng nhập RAM-only an toàn đa luồng theo từng MST & cổng."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[tuple[str, str], PortalSession] = {}

    @staticmethod
    def _norm_key(mst: str, portal: str) -> tuple[str, str]:
        norm_mst = normalize_mst(mst)
        norm_portal = str(portal or "").strip().lower()
        if not norm_mst:
            raise ValueError("Mã số thuế không hợp lệ.")
        if norm_portal not in VALID_PORTALS:
            raise ValueError(f"Cổng không hợp lệ: {portal} (chỉ hỗ trợ hddt, dvc, tdt).")
        return norm_mst, norm_portal

    def set_session(self, session: PortalSession) -> PortalSession:
        key = self._norm_key(session.mst, session.portal)
        session.mst = key[0]
        session.portal = key[1]
        session.updated_at_ms = int(time.time() * 1000)
        with self._lock:
            self._sessions[key] = session
        return session

    def get_session(self, mst: str, portal: str) -> PortalSession | None:
        try:
            key = self._norm_key(mst, portal)
        except ValueError:
            return None
        with self._lock:
            return self._sessions.get(key)

    def clear_session(self, mst: str, portal: str = "") -> int:
        norm_mst = normalize_mst(mst)
        if not norm_mst:
            return 0
        norm_portal = str(portal or "").strip().lower()
        removed = 0
        with self._lock:
            if norm_portal:
                if (norm_mst, norm_portal) in self._sessions:
                    del self._sessions[(norm_mst, norm_portal)]
                    removed = 1
            else:
                for p in VALID_PORTALS:
                    if (norm_mst, p) in self._sessions:
                        del self._sessions[(norm_mst, p)]
                        removed += 1
        return removed

    def clear_all(self) -> None:
        with self._lock:
            self._sessions.clear()

    def build_cookie_header(self, mst: str, portal: str) -> str:
        session = self.get_session(mst, portal)
        if not session or not session.cookies:
            return ""
        return "; ".join(f"{k}={v}" for k, v in session.cookies.items())

    def get_public_status_map(self, now_ms: int | None = None) -> dict[str, dict[str, Any]]:
        """Trả bản đồ trạng thái phiên an toàn theo MST: `{ mst: { hddt: {...}, dvc: {...}, tdt: {...} } }`."""
        with self._lock:
            result: dict[str, dict[str, Any]] = {}
            for (mst, portal), session in self._sessions.items():
                bucket = result.setdefault(mst, {})
                bucket[portal] = session.to_public_dict(now_ms=now_ms)
            return result
