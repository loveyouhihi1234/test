"""Bộ điều phối xác thực 3 lớp (`AuthManager`) cho TaxCap Desktop.

Thứ tự ưu tiên chuẩn:
1. Kiểm tra phiên còn hạn trên RAM `SessionStore` (có thể từ Lớp 3 thủ công, Lớp 2 WebView2 hoặc Lớp 1 trước đó).
2. Nếu chưa có phiên hoặc `force_relogin=True`: giải mã mật khẩu tức thời bằng Windows DPAPI (`db.get_company_credentials`)
   và chạy Lớp 1 (`api_auth` + giải Captcha SVG/ONNX cục bộ).
3. Nếu gặp VNeID / OTP / WAF 403 / chưa có `.onnx`: trả về `requiresWebview=True` để giao diện mở Lớp 2 (`webview_auth`)
   hoặc đánh dấu công ty là "Cần can thiệp" trong hàng đợi Multi-MST mà không làm dừng cả lô.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from core.auth.api_auth import login_dvc_api, login_hddt_api
from core.auth.manual_auth import apply_manual_session
from core.auth.session_store import PortalSession, SessionStore
from core.auth.webview_auth import open_webview_login_session
from core.captcha.onnx_solver import OnnxCaptchaSolver
from core.captcha.svg_solver import SvgCaptchaSolver
from core.license.manager import normalize_mst
from core.storage.database import TaxCapDatabase


class AuthManager:
    """Quản lý toàn bộ vòng đời phiên đăng nhập 3 lớp cho kho Multi-MST."""

    def __init__(
        self,
        db: TaxCapDatabase,
        session_store: SessionStore | None = None,
        svg_solver: SvgCaptchaSolver | None = None,
        onnx_solver: OnnxCaptchaSolver | None = None,
        http_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.db = db
        self.sessions = session_store or SessionStore()
        self.svg_solver = svg_solver or SvgCaptchaSolver()
        self.onnx_solver = onnx_solver or OnnxCaptchaSolver()
        self._http_client_factory = http_client_factory

    def get_solver_status(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        custom_onnx = str(settings.get("onnxModelPath") or "")
        return {
            "ok": True,
            "svg": self.svg_solver.get_status(),
            "onnx": self.onnx_solver.get_status(custom_onnx),
        }

    def get_session_statuses(self) -> dict[str, dict[str, Any]]:
        return self.sessions.get_public_status_map()

    def set_manual_session(
        self,
        mst: str,
        *,
        hddt_jwt: str = "",
        dvc_cookie: str = "",
    ) -> dict[str, Any]:
        res = apply_manual_session(
            self.sessions,
            mst,
            hddt_jwt=hddt_jwt,
            dvc_cookie=dvc_cookie,
        )
        res["sessionStatuses"] = self.get_session_statuses()
        return res

    def clear_session(self, mst: str, portal: str = "") -> dict[str, Any]:
        removed = self.sessions.clear_session(mst, portal=portal)
        return {
            "ok": True,
            "removed": removed,
            "sessionStatuses": self.get_session_statuses(),
        }

    def ensure_authenticated(
        self,
        mst: str,
        portal: str = "hddt",
        *,
        force_relogin: bool = False,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Bảo đảm có phiên hợp lệ cho `(mst, portal)` theo thứ tự RAM -> Lớp 1 -> gợi ý Lớp 2."""
        norm_mst = normalize_mst(mst)
        norm_portal = str(portal or "hddt").strip().lower()
        if not norm_mst:
            return {"ok": False, "code": "invalid_mst", "requiresWebview": False, "message": "Mã số thuế không hợp lệ."}

        if not force_relogin:
            existing = self.sessions.get_session(norm_mst, norm_portal)
            if (existing is None or not existing.is_usable()) and norm_portal in ("dvc", "tdt"):
                sibling = "dvc" if norm_portal == "tdt" else "tdt"
                existing = self.sessions.get_session(norm_mst, sibling)
            if existing and existing.is_usable():
                pub_sess = existing.to_public_dict()
                pub_sess["portal"] = norm_portal
                return {
                    "ok": True,
                    "reused": True,
                    "layer": existing.layer,
                    "portal": norm_portal,
                    "mst": norm_mst,
                    "session": pub_sess,
                    "sessionStatuses": self.get_session_statuses(),
                    "message": f"Đang dùng phiên Lớp {existing.layer} còn hạn trên RAM cho MST {norm_mst}.",
                }

        # Giải mã mật khẩu cục bộ ngay thời điểm đăng nhập (tuyệt đối không lưu log / không trả ra UI)
        creds = self.db.get_company_credentials(norm_mst)
        if not creds:
            return {
                "ok": False,
                "code": "company_not_found",
                "requiresWebview": False,
                "message": f"Không tìm thấy công ty MST {norm_mst} trong kho Multi-MST.",
            }

        settings = self.db.get_settings()
        custom_onnx = str(settings.get("onnxModelPath") or "")
        http_client = self._http_client_factory() if self._http_client_factory else None

        if norm_portal == "hddt":
            res = login_hddt_api(
                username=creds.get("hddtUsername", ""),
                password=creds.get("hddtPassword", ""),
                svg_solver=self.svg_solver,
                onnx_solver=self.onnx_solver,
                custom_onnx_path=custom_onnx,
                stop_event=stop_event,
                http_client=http_client,
            )
            if res.get("ok"):
                sess = PortalSession(
                    mst=norm_mst,
                    portal="hddt",
                    layer=1,
                    jwt_token=str(res.get("jwtToken") or ""),
                    jwt_exp_ms=int(res.get("jwtExpMs") or 0),
                    cookies=dict(res.get("cookies") or {}),
                    account_label=str(res.get("accountLabel") or norm_mst),
                )
                self.sessions.set_session(sess)
                return {
                    "ok": True,
                    "reused": False,
                    "layer": 1,
                    "portal": "hddt",
                    "mst": norm_mst,
                    "attempts": int(res.get("attempts") or 1),
                    "captchaSource": str(res.get("captchaSource") or "svg-local"),
                    "session": sess.to_public_dict(),
                    "sessionStatuses": self.get_session_statuses(),
                    "message": str(res.get("message") or "Đăng nhập HDDT thành công."),
                }
            res["mst"] = norm_mst
            res["portal"] = "hddt"
            res["sessionStatuses"] = self.get_session_statuses()
            return res

        if norm_portal in ("dvc", "tdt"):
            res = login_dvc_api(
                username=creds.get("dvcUsername", ""),
                password=creds.get("dvcPassword", ""),
                onnx_solver=self.onnx_solver,
                custom_onnx_path=custom_onnx,
                stop_event=stop_event,
                http_client=http_client,
            )
            if res.get("ok"):
                sess = PortalSession(
                    mst=norm_mst,
                    portal=norm_portal,
                    layer=1,
                    cookies=dict(res.get("cookies") or {}),
                    csrf_token=str(res.get("csrfToken") or ""),
                    csrf_header=str(res.get("csrfHeader") or "X-XSRF-TOKEN"),
                    account_label=str(res.get("accountLabel") or norm_mst),
                )
                self.sessions.set_session(sess)
                return {
                    "ok": True,
                    "reused": False,
                    "layer": 1,
                    "portal": norm_portal,
                    "mst": norm_mst,
                    "attempts": int(res.get("attempts") or 1),
                    "captchaSource": str(res.get("captchaSource") or "onnx-local"),
                    "session": sess.to_public_dict(),
                    "sessionStatuses": self.get_session_statuses(),
                    "message": str(res.get("message") or "Đăng nhập DVC thành công."),
                }
            res["mst"] = norm_mst
            res["portal"] = norm_portal
            res["sessionStatuses"] = self.get_session_statuses()
            return res

        return {
            "ok": False,
            "code": "unsupported_portal",
            "requiresWebview": False,
            "message": f"Cổng không được hỗ trợ: {portal}",
        }

    def open_webview_login(
        self,
        mst: str,
        portal: str = "hddt",
        *,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Mở Lớp 2 (Edge WebView2 cô lập theo MST) cho đăng nhập VNeID / OTP / WAF."""
        norm_mst = normalize_mst(mst)
        if not norm_mst:
            return {"ok": False, "message": "Mã số thuế không hợp lệ."}
        creds = self.db.get_company_credentials(norm_mst)
        if not creds:
            return {"ok": False, "message": f"Không tìm thấy công ty MST {norm_mst} trong kho."}
        return open_webview_login_session(
            mst=norm_mst,
            portal=portal,
            profile_dir=creds["webviewProfileDir"],
            session_store=self.sessions,
            company_name=creds.get("name", ""),
            on_event=on_event,
        )
