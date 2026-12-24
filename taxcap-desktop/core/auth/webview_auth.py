"""Lớp 2 xác thực: Cửa sổ Edge WebView2 độc lập từng MST (dùng cho VNeID / OTP / WAF).

Đặc điểm bảo mật & kiến trúc:
- Chỉ cho phép mở các tên miền chính thức của ngành Thuế & Định danh Quốc gia (`PORTAL_ALLOWED_HOSTS`).
- Mỗi MST có thư mục `storage_path` (WebView2 `user_data_folder`) riêng biệt trong `%APPDATA%\\TaxCapDesktop\\webview_profiles\\<MST>`,
  bảo đảm không bao giờ lẫn phiên giữa 2 công ty.
- Trên Windows: trích xuất toàn bộ cookie (bao gồm `HttpOnly`) trực tiếp từ `CoreWebView2.CookieManager.GetCookiesAsync`
  để bơm thẳng vào `SessionStore` trên RAM cho luồng tải API chạy tốc độ cao.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from core.auth.session_store import PortalSession, SessionStore, parse_jwt_claims
from core.license.manager import normalize_mst

PORTAL_LOGIN_URLS: dict[str, str] = {
    "hddt": "https://hoadondientu.gdt.gov.vn/",
    "dvc": "https://dichvucong.gdt.gov.vn/tthc/homelogin",
    "tdt": "https://thuedientu.gdt.gov.vn/",
}

PORTAL_ALLOWED_HOSTS: dict[str, set[str]] = {
    "hddt": {"hoadondientu.gdt.gov.vn"},
    "dvc": {
        "dichvucong.gdt.gov.vn",
        "dangnhap.dichvucong.gov.vn",
        "sso.dichvucong.gov.vn",
        "vneid.gov.vn",
    },
    "tdt": {"thuedientu.gdt.gov.vn"},
}


def validate_portal_url(url: str, portal: str) -> bool:
    """Kiểm tra chặt chẽ URL có thuộc danh sách tên miền chính thức của cổng thuế hay không."""
    norm_portal = str(portal or "").strip().lower()
    allowed = PORTAL_ALLOWED_HOSTS.get(norm_portal)
    if not allowed:
        return False
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in allowed


def extract_cookies_from_webview_window(window: Any, target_url: str) -> dict[str, str]:
    """Trích xuất cookie (bao gồm cả `HttpOnly`) từ Edge CoreWebView2 trên Windows.

    Thứ tự ưu tiên:
    1. `CoreWebView2.CookieManager.GetCookiesAsync(target_url)` qua đối tượng native của pywebview (lấy đủ `HttpOnly`).
    2. Dự phòng `document.cookie` nếu không truy cập được đối tượng `CoreWebView2` nội bộ.
    """
    cookies: dict[str, str] = {}

    # Cách 1: Đọc trực tiếp từ Edge CoreWebView2 CookieManager (lấy được HttpOnly!)
    try:
        native = getattr(window, "native", None)
        webview_ctrl = getattr(native, "webview", None) if native is not None else None
        core_wv2 = getattr(webview_ctrl, "CoreWebView2", None) if webview_ctrl is not None else None
        cookie_mgr = getattr(core_wv2, "CookieManager", None) if core_wv2 is not None else None
        if cookie_mgr is not None:
            task = cookie_mgr.GetCookiesAsync(target_url)
            # Chờ task .NET hoàn tất ngắn gọn (tối đa 3 giây)
            deadline = time.time() + 3.0
            while hasattr(task, "IsCompleted") and not task.IsCompleted and time.time() < deadline:
                time.sleep(0.05)
            cookie_list = task.Result if hasattr(task, "Result") else None
            if cookie_list is not None:
                count = int(getattr(cookie_list, "Count", 0))
                for idx in range(count):
                    item = cookie_list[idx]
                    name = str(getattr(item, "Name", "") or "").strip()
                    val = str(getattr(item, "Value", "") or "")
                    if name:
                        cookies[name] = val
    except Exception:
        pass

    # Cách 2: Bổ sung bằng document.cookie (hữu ích cho cookie non-HttpOnly như `jwt` của HDDT)
    if not cookies:
        try:
            raw_doc_cookie = window.evaluate_js("document.cookie || ''")
            if isinstance(raw_doc_cookie, str) and raw_doc_cookie.strip():
                for seg in raw_doc_cookie.split(";"):
                    if "=" in seg:
                        k, v = seg.split("=", 1)
                        k = k.strip()
                        if k:
                            cookies[k] = v.strip()
        except Exception:
            pass

    return cookies


def _probe_hddt_jwt_from_window(window: Any, cookies: dict[str, str]) -> str:
    """Tìm JWT HDDT từ cookie `jwt` hoặc bộ nhớ phiên trên trang hoadondientu.gdt.gov.vn."""
    if cookies.get("jwt"):
        return str(cookies["jwt"]).strip()
    try:
        raw = window.evaluate_js(
            "(() => {"
            "  const m = document.cookie.match(/(?:^|;\\s*)jwt=([^;]+)/);"
            "  if (m) return decodeURIComponent(m[1]);"
            "  return localStorage.getItem('jwt') || sessionStorage.getItem('jwt') || '';"
            "})()"
        )
        return str(raw or "").strip()
    except Exception:
        return ""


def _probe_dvc_csrf_and_ready(window: Any) -> dict[str, Any]:
    """Kiểm tra cửa sổ DVC đã đăng nhập thành công và lấy CSRF token + tên công ty nếu có."""
    try:
        raw = window.evaluate_js(
            "JSON.stringify((() => {"
            "  const hasForm = !!document.querySelector('#form_search_tdt, .user-header .ten_dn, .ten_dn');"
            "  const csrf = document.querySelector('meta[name=csrf-token]')?.content || '';"
            "  const csrfHeader = document.querySelector('meta[name=csrf-header]')?.content || 'X-XSRF-TOKEN';"
            "  const company = (document.querySelector('.user-header .user-name .ten_dn, .ten_dn')?.textContent || '').trim();"
            "  return { ready: hasForm, url: location.href, csrf, csrfHeader, company };"
            "})())"
        )
        if isinstance(raw, str) and raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return {"ready": False, "url": "", "csrf": "", "csrfHeader": "X-XSRF-TOKEN", "company": ""}


def open_webview_login_session(
    mst: str,
    portal: str,
    profile_dir: str | Path,
    session_store: SessionStore,
    *,
    company_name: str = "",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """Mở cửa sổ Edge WebView2 cô lập theo MST để kế toán đăng nhập VNeID / OTP / Captcha tay."""
    norm_mst = normalize_mst(mst)
    norm_portal = str(portal or "hddt").strip().lower()
    if not norm_mst:
        return {"ok": False, "code": "invalid_mst", "message": "Mã số thuế không hợp lệ."}

    login_url = PORTAL_LOGIN_URLS.get(norm_portal)
    if not login_url or not validate_portal_url(login_url, norm_portal):
        return {"ok": False, "code": "invalid_portal", "message": f"Cổng không được hỗ trợ: {portal}"}

    profile_path = Path(profile_dir).expanduser()
    profile_path.mkdir(parents=True, exist_ok=True)

    if sys.platform != "win32":
        return {
            "ok": False,
            "code": "desktop_only",
            "portal": norm_portal,
            "mst": norm_mst,
            "loginUrl": login_url,
            "profileDir": str(profile_path),
            "message": (
                "Cửa sổ WebView2 (Lớp 2) chỉ khả dụng khi chạy trực tiếp ứng dụng TaxCap Desktop trên Windows. "
                "Trên môi trường xem trước, bạn có thể kiểm thử bằng Lớp 3 (Nhập JWT/Cookie tạm)."
            ),
        }

    try:
        import webview  # type: ignore
    except Exception:
        return {
            "ok": False,
            "code": "missing_pywebview",
            "message": "Thiếu thư viện pywebview để mở cửa sổ Edge WebView2.",
        }

    title_portal = "Hóa đơn điện tử" if norm_portal == "hddt" else "Dịch vụ công Thuế (VNeID)"
    label = f"{company_name} ({norm_mst})" if company_name else norm_mst
    login_win = webview.create_window(
        title=f"TaxCap Desktop — Đăng nhập {title_portal} · {label}",
        url=login_url,
        width=1120,
        height=760,
        resizable=True,
    )

    def _watch_login() -> None:
        deadline = time.time() + max(30, int(timeout_sec))
        target_cookie_url = (
            "https://hoadondientu.gdt.gov.vn" if norm_portal == "hddt" else "https://dichvucong.gdt.gov.vn"
        )
        while time.time() < deadline:
            time.sleep(1.2)
            try:
                current_url = str(login_win.get_current_url() or "")
            except Exception:
                break

            if not current_url:
                continue

            cookies = extract_cookies_from_webview_window(login_win, target_cookie_url)

            if norm_portal == "hddt":
                jwt_token = _probe_hddt_jwt_from_window(login_win, cookies)
                if jwt_token:
                    exp_ms = 0
                    account_label = norm_mst
                    try:
                        claims = parse_jwt_claims(jwt_token)
                        raw_exp = claims.get("exp")
                        if isinstance(raw_exp, (int, float)) and raw_exp > 0:
                            exp_ms = int(raw_exp * 1000) if raw_exp < 10_000_000_000 else int(raw_exp)
                        account_label = str(claims.get("username") or claims.get("sub") or norm_mst)
                    except ValueError:
                        pass

                    cookies["jwt"] = jwt_token
                    sess = PortalSession(
                        mst=norm_mst,
                        portal="hddt",
                        layer=2,
                        jwt_token=jwt_token,
                        jwt_exp_ms=exp_ms,
                        cookies=cookies,
                        account_label=account_label,
                    )
                    session_store.set_session(sess)
                    if on_event:
                        on_event(
                            "auth_session_updated",
                            {
                                "mst": norm_mst,
                                "portal": "hddt",
                                "session": sess.to_public_dict(),
                                "message": f"Đã thu phiên HDDT (Lớp 2 WebView2) cho MST {norm_mst}.",
                            },
                        )
                    try:
                        login_win.destroy()
                    except Exception:
                        pass
                    return
            else:
                probe = _probe_dvc_csrf_and_ready(login_win)
                if probe.get("ready") and cookies:
                    sess = PortalSession(
                        mst=norm_mst,
                        portal=norm_portal,
                        layer=2,
                        cookies=cookies,
                        csrf_token=str(probe.get("csrf") or ""),
                        csrf_header=str(probe.get("csrfHeader") or "X-XSRF-TOKEN"),
                        account_label=str(probe.get("company") or norm_mst),
                    )
                    session_store.set_session(sess)
                    if on_event:
                        on_event(
                            "auth_session_updated",
                            {
                                "mst": norm_mst,
                                "portal": norm_portal,
                                "session": sess.to_public_dict(),
                                "message": f"Đã thu phiên DVC (Lớp 2 WebView2, gồm HttpOnly Cookie) cho MST {norm_mst}.",
                            },
                        )
                    try:
                        login_win.destroy()
                    except Exception:
                        pass
                    return

    watcher = threading.Thread(target=_watch_login, daemon=True)
    watcher.start()

    return {
        "ok": True,
        "mst": norm_mst,
        "portal": norm_portal,
        "layer": 2,
        "loginUrl": login_url,
        "profileDir": str(profile_path),
        "message": (
            f"Đã mở cửa sổ WebView2 riêng cho MST {norm_mst}. "
            "Sau khi đăng nhập xong (kể cả VNeID/OTP), ứng dụng sẽ tự lấy Cookie/JWT và đóng cửa sổ."
        ),
    }
