"""Lớp 1 xác thực: Đăng nhập API thuần + Giải Captcha cục bộ (SVG <5ms cho HDDT, ONNX cho DVC/TĐT).

Đặc điểm kỹ thuật:
- Giữ nguyên bộ header chống lỗi 403 của `content/hddt/hddt-api.js` (`request-id`, `Action`, `End-Point`).
- Khi lỗi sai Captcha: tự động tải Captcha mới và thử lại tối đa `max_attempts` lần.
- Khi lỗi sai mật khẩu hoặc tài khoản bị khóa: dừng NGAY LẬP TỨC, không thử lặp làm khóa tài khoản thuế.
- Khi cổng DVC bật bắt buộc VNeID / OTP hoặc chưa nạp `ddddocr_old.onnx`: trả về `requiresWebview=True`
  với thông báo tiếng Việt rõ ràng để tự động chuyển mượt sang Lớp 2 (WebView2).
- Hỗ trợ cả `requests.Session` (môi trường Windows đóng gói) lẫn `urllib.request` + `CookieJar` chuẩn Python.
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from typing import Any

from core.auth.session_store import parse_jwt_claims
from core.captcha.onnx_solver import OnnxCaptchaSolver
from core.captcha.svg_solver import SvgCaptchaSolver

HDDT_BASE_URL = "https://hoadondientu.gdt.gov.vn"
HDDT_CAPTCHA_URL = f"{HDDT_BASE_URL}/api/captcha"
HDDT_AUTH_URL = f"{HDDT_BASE_URL}/api/security-taxpayer/authenticate"
HDDT_PROFILE_URL = f"{HDDT_BASE_URL}/api/security-taxpayer/profile"

DVC_BASE_URL = "https://dichvucong.gdt.gov.vn"
DVC_LOGIN_PAGE_URL = f"{DVC_BASE_URL}/tthc/homelogin"
DVC_SEARCH_PAGE_URL = f"{DVC_BASE_URL}/tthc/tchs"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

_CAPTCHA_ERROR_KEYWORDS = ("captcha", "mã xác thực", "mã bảo vệ", "mã kiểm tra", "cvalue", "ckey")
_CREDENTIAL_ERROR_KEYWORDS = (
    "mật khẩu",
    "password",
    "tài khoản không tồn tại",
    "tài khoản bị khóa",
    "sai tên đăng nhập",
    "invalid credentials",
    "bad credentials",
    "tên đăng nhập hoặc mật khẩu",
)
_VNEID_KEYWORDS = ("vneid", "định danh điện tử", "sso.dichvucong.gov.vn", "otp", "xác thực 2 bước")

_CSRF_META_TOKEN_RE = re.compile(
    r"""<meta[^>]+name=["']csrf-token["'][^>]+content=["']([^"']+)["']""",
    re.IGNORECASE,
)
_CSRF_META_HEADER_RE = re.compile(
    r"""<meta[^>]+name=["']csrf-header["'][^>]+content=["']([^"']+)["']""",
    re.IGNORECASE,
)
_CSRF_INPUT_RE = re.compile(
    r"""<input[^>]+name=["'](_csrf|csrfToken)["'][^>]+value=["']([^"']+)["']""",
    re.IGNORECASE,
)
_CAPTCHA_IMG_SRC_RE = re.compile(
    r"""<img[^>]+id=["']image-capt[^"']*["'][^>]+src=["']([^"']+)["']""",
    re.IGNORECASE,
)
_LOGIN_FORM_ACTION_RE = re.compile(
    r"""<form[^>]+action=["']([^"']*login[^"']*)["']""",
    re.IGNORECASE,
)
_COMPANY_NAME_RE = re.compile(
    r"""class=["'][^"']*\bten_dn\b[^"']*["'][^>]*>([^<]+)<""",
    re.IGNORECASE,
)


@dataclass
class HttpResponse:
    status_code: int
    body: bytes
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


class DefaultHttpClient:
    """Bộ gửi HTTP có lưu CookieJar, ưu tiên `requests.Session` và tự dự phòng `urllib.request`."""

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout
        self._requests_session: Any = None
        self._cookie_jar = http.cookiejar.CookieJar()
        try:
            import requests  # type: ignore

            self._requests_session = requests.Session()
        except Exception:
            self._requests_session = None

    def get_cookies(self) -> dict[str, str]:
        if self._requests_session is not None:
            return dict(self._requests_session.cookies.get_dict())
        return {c.name: c.value for c in self._cookie_jar}

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        form_body: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        req_timeout = timeout or self.timeout
        req_headers = {"User-Agent": DEFAULT_USER_AGENT}
        if headers:
            req_headers.update(headers)

        if self._requests_session is not None:
            res = self._requests_session.request(
                method=method.upper(),
                url=url,
                headers=req_headers,
                json=json_body,
                data=form_body,
                timeout=req_timeout,
                allow_redirects=True,
            )
            return HttpResponse(
                status_code=int(res.status_code),
                body=res.content,
                url=str(res.url),
                headers=dict(res.headers),
                cookies=self.get_cookies(),
            )

        data_bytes: bytes | None = None
        if json_body is not None:
            data_bytes = json.dumps(json_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=UTF-8")
        elif form_body is not None:
            data_bytes = urllib.parse.urlencode(form_body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")

        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookie_jar))
        req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method.upper())
        try:
            with opener.open(req, timeout=req_timeout) as resp:
                return HttpResponse(
                    status_code=int(getattr(resp, "status", 200)),
                    body=resp.read(),
                    url=str(resp.geturl()),
                    headers=dict(resp.headers.items()),
                    cookies=self.get_cookies(),
                )
        except urllib.error.HTTPError as err:
            return HttpResponse(
                status_code=int(err.code),
                body=err.read(),
                url=str(err.geturl()),
                headers=dict(err.headers.items()) if err.headers else {},
                cookies=self.get_cookies(),
            )


def build_hddt_headers(
    action_label: str = "Đăng nhập",
    end_point: str = "/dang-nhap",
    jwt_token: str = "",
) -> dict[str, str]:
    """Tạo bộ header chống 403 khớp 100% `content/hddt/hddt-api.js`."""
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Origin": HDDT_BASE_URL,
        "Referer": f"{HDDT_BASE_URL}/",
        "request-id": str(uuid.uuid4()),
        "Action": urllib.parse.quote(action_label, safe=""),
        "End-Point": end_point,
    }
    if jwt_token:
        headers["Authorization"] = f"Bearer {jwt_token}"
    return headers


def _extract_error_message(resp: HttpResponse) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            for key in ("message", "error", "detail", "title"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    except Exception:
        pass
    snippet = resp.text.strip()
    return snippet[:200] if snippet else f"HTTP {resp.status_code}"


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = str(text or "").lower()
    return any(kw in lowered for kw in keywords)


def login_hddt_api(
    username: str,
    password: str,
    svg_solver: SvgCaptchaSolver,
    *,
    onnx_solver: OnnxCaptchaSolver | None = None,
    custom_onnx_path: str = "",
    stop_event: threading.Event | None = None,
    max_attempts: int = 5,
    http_client: Any = None,
) -> dict[str, Any]:
    """Đăng nhập cổng Hóa đơn điện tử (Lớp 1): lấy SVG Captcha -> giải cục bộ -> authenticate lấy JWT."""
    user = str(username or "").strip()
    pwd = str(password or "")
    if not user or not pwd:
        return {
            "ok": False,
            "code": "missing_credentials",
            "requiresWebview": False,
            "message": "Chưa cấu hình đầy đủ tên đăng nhập hoặc mật khẩu HDDT cho công ty này.",
        }

    client = http_client or DefaultHttpClient()
    last_reason = "Không thể đăng nhập cổng Hóa đơn điện tử."

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        if stop_event is not None and stop_event.is_set():
            return {
                "ok": False,
                "code": "stopped",
                "requiresWebview": False,
                "message": "Đã dừng đăng nhập theo yêu cầu người dùng.",
            }

        # Bước 1: Lấy Captcha SVG từ API chính thức
        try:
            cap_res = client.request(
                "GET",
                HDDT_CAPTCHA_URL,
                headers=build_hddt_headers("Lấy mã captcha", "/dang-nhap"),
            )
        except Exception as err:
            last_reason = f"Lỗi kết nối tới hoadondientu.gdt.gov.vn: {err}"
            continue

        if cap_res.status_code == 403:
            return {
                "ok": False,
                "code": "portal_blocked",
                "requiresWebview": True,
                "message": "Cổng HDDT tạm chặn truy cập API (HTTP 403). Vui lòng mở Lớp 2 (WebView2) để đăng nhập.",
            }
        if cap_res.status_code != 200:
            last_reason = f"Không tải được Captcha HDDT (HTTP {cap_res.status_code})."
            continue

        try:
            cap_json = cap_res.json()
        except Exception:
            last_reason = "Phản hồi Captcha HDDT không phải JSON hợp lệ."
            continue

        ckey = str(cap_json.get("key") or "").strip()
        svg_content = str(cap_json.get("content") or "")
        if not ckey or not svg_content:
            last_reason = "Dữ liệu Captcha HDDT thiếu trường key hoặc content."
            continue

        # Bước 2: Giải Captcha SVG cục bộ (Tầng 1 -> Tầng 2)
        solved = svg_solver.solve(svg_content)
        captcha_source = str(solved.get("source") or "")
        cvalue = str(solved.get("text") or "")

        if not solved.get("ok") and onnx_solver is not None:
            # Dự phòng nếu cổng chuyển sang trả ảnh nhị phân
            if not svg_content.lstrip().startswith("<"):
                try:
                    raw_img = svg_content.split(",", 1)[-1].encode("ascii", errors="ignore")
                    import base64

                    img_bytes = base64.b64decode(raw_img)
                    onnx_res = onnx_solver.solve_bytes(
                        img_bytes, portal="hddt", custom_model_path=custom_onnx_path
                    )
                    if onnx_res.get("ok"):
                        cvalue = str(onnx_res["text"])
                        captcha_source = "onnx-local"
                except Exception:
                    pass

        if not cvalue:
            last_reason = f"Lần {attempt}: không giải được Captcha SVG ({solved.get('reason', '')})."
            continue

        if stop_event is not None and stop_event.is_set():
            return {
                "ok": False,
                "code": "stopped",
                "requiresWebview": False,
                "message": "Đã dừng đăng nhập theo yêu cầu người dùng.",
            }

        # Bước 3: Gửi yêu cầu xác thực lấy JWT
        try:
            auth_res = client.request(
                "POST",
                HDDT_AUTH_URL,
                headers=build_hddt_headers("Đăng nhập", "/dang-nhap"),
                json_body={
                    "username": user,
                    "password": pwd,
                    "cvalue": cvalue,
                    "ckey": ckey,
                },
            )
        except Exception as err:
            last_reason = f"Lỗi mạng khi xác thực HDDT: {err}"
            continue

        if auth_res.status_code == 200:
            try:
                auth_json = auth_res.json()
            except Exception:
                last_reason = "Phản hồi đăng nhập HDDT không hợp lệ."
                continue

            token = str(
                auth_json.get("token")
                or auth_json.get("jwt")
                or auth_json.get("access_token")
                or ""
            ).strip()
            if token:
                exp_ms = 0
                account_label = user
                try:
                    claims = parse_jwt_claims(token)
                    raw_exp = claims.get("exp")
                    if isinstance(raw_exp, (int, float)) and raw_exp > 0:
                        exp_ms = int(raw_exp * 1000) if raw_exp < 10_000_000_000 else int(raw_exp)
                    account_label = str(claims.get("username") or claims.get("sub") or user)
                except ValueError:
                    pass

                cookies = dict(auth_res.cookies)
                cookies["jwt"] = token
                return {
                    "ok": True,
                    "layer": 1,
                    "portal": "hddt",
                    "jwtToken": token,
                    "jwtExpMs": exp_ms,
                    "cookies": cookies,
                    "accountLabel": account_label,
                    "attempts": attempt,
                    "captchaSource": captcha_source,
                    "message": f"Đăng nhập HDDT thành công qua Lớp 1 (giải Captcha cục bộ {captcha_source} sau {attempt} lần).",
                }

        err_msg = _extract_error_message(auth_res)
        if _contains_any(err_msg, _CAPTCHA_ERROR_KEYWORDS):
            last_reason = f"Lần {attempt}: Captcha chưa khớp ({err_msg}), đang thử mã mới."
            continue

        if _contains_any(err_msg, _CREDENTIAL_ERROR_KEYWORDS) or auth_res.status_code == 401:
            return {
                "ok": False,
                "code": "invalid_credentials",
                "requiresWebview": False,
                "message": f"Sai tên đăng nhập hoặc mật khẩu HDDT (đã dừng ngay để tránh khóa tài khoản): {err_msg}",
            }

        if auth_res.status_code == 403:
            return {
                "ok": False,
                "code": "portal_blocked",
                "requiresWebview": True,
                "message": f"Cổng HDDT từ chối truy cập API (HTTP 403): {err_msg}. Hãy dùng Lớp 2 (WebView2).",
            }

        last_reason = f"Lần {attempt}: {err_msg}"

    return {
        "ok": False,
        "code": "captcha_failed",
        "requiresWebview": True,
        "message": f"Không đăng nhập được HDDT sau {max_attempts} lần thử ({last_reason}). Vui lòng dùng Lớp 2 (WebView2).",
    }


def login_dvc_api(
    username: str,
    password: str,
    onnx_solver: OnnxCaptchaSolver,
    *,
    custom_onnx_path: str = "",
    stop_event: threading.Event | None = None,
    max_attempts: int = 3,
    http_client: Any = None,
) -> dict[str, Any]:
    """Đăng nhập cổng Dịch vụ công Thuế (`dichvucong.gdt.gov.vn`) qua Lớp 1 (CSRF + ONNX).

    Tự động phát hiện luồng bắt buộc VNeID / OTP hoặc thiếu tệp `.onnx` để trả về
    `requiresWebview=True` cho phép chuyển mượt sang Lớp 2 (WebView2).
    """
    user = str(username or "").strip()
    pwd = str(password or "")
    if not user or not pwd:
        return {
            "ok": False,
            "code": "missing_credentials",
            "requiresWebview": True,
            "message": "Chưa có tài khoản DVC Thuế — có thể nhập tài khoản hoặc đăng nhập trực tiếp qua Lớp 2 (WebView2 / VNeID).",
        }

    client = http_client or DefaultHttpClient()
    last_reason = "Không thể đăng nhập tự động cổng Dịch vụ công Thuế."

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        if stop_event is not None and stop_event.is_set():
            return {
                "ok": False,
                "code": "stopped",
                "requiresWebview": False,
                "message": "Đã dừng đăng nhập DVC theo yêu cầu người dùng.",
            }

        try:
            page_res = client.request("GET", DVC_LOGIN_PAGE_URL)
        except Exception as err:
            last_reason = f"Lỗi kết nối tới dichvucong.gdt.gov.vn: {err}"
            continue

        html = page_res.text
        if page_res.status_code != 200:
            last_reason = f"Không tải được trang đăng nhập DVC (HTTP {page_res.status_code})."
            continue

        # Nếu đã có phiên sẵn và được chuyển vào /tthc/tchs
        if "/tthc/tchs" in page_res.url and "form_search_tdt" in html:
            csrf_token, csrf_header = _extract_csrf(html)
            return {
                "ok": True,
                "layer": 1,
                "portal": "dvc",
                "cookies": dict(page_res.cookies),
                "csrfToken": csrf_token,
                "csrfHeader": csrf_header,
                "accountLabel": _extract_company_name(html) or user,
                "attempts": attempt,
                "message": "Phiên DVC Thuế đã sẵn sàng.",
            }

        captcha_match = _CAPTCHA_IMG_SRC_RE.search(html)
        form_match = _LOGIN_FORM_ACTION_RE.search(html)

        # Kiểm tra nếu trang chỉ cho đăng nhập VNeID / không còn form Captcha truyền thống
        if (not captcha_match or not form_match) and _contains_any(html, _VNEID_KEYWORDS):
            return {
                "ok": False,
                "code": "vneid_required",
                "requiresWebview": True,
                "message": "Cổng Dịch vụ công Thuế yêu cầu xác thực VNeID / OTP — hãy dùng Lớp 2 (Mở WebView2 riêng cho MST).",
            }

        if not captcha_match or not form_match:
            return {
                "ok": False,
                "code": "form_changed",
                "requiresWebview": True,
                "message": "Cổng DVC đã thay đổi biểu mẫu đăng nhập — vui lòng đăng nhập bằng Lớp 2 (WebView2).",
            }

        # Kiểm tra ONNX sẵn sàng trước khi tải ảnh Captcha
        onnx_status = onnx_solver.get_status(custom_onnx_path)
        if not onnx_status["ready"]:
            return {
                "ok": False,
                "code": "missing_onnx_model",
                "requiresWebview": True,
                "message": (
                    "Chưa có mô hình ddddocr_old.onnx sẵn sàng để giải Captcha DVC tự động. "
                    "Hãy nạp tệp .onnx trong Cài đặt hoặc dùng Lớp 2 (WebView2)."
                ),
            }

        captcha_url = urllib.parse.urljoin(DVC_BASE_URL, captcha_match.group(1))
        try:
            img_res = client.request("GET", captcha_url, headers={"Referer": DVC_LOGIN_PAGE_URL})
        except Exception as err:
            last_reason = f"Lỗi tải ảnh Captcha DVC: {err}"
            continue

        solved = onnx_solver.solve_bytes(
            img_res.body, portal="dichvucong", custom_model_path=custom_onnx_path
        )
        if not solved.get("ok"):
            last_reason = str(solved.get("reason") or "Không giải được Captcha DVC.")
            if solved.get("code") in ("missing_model", "missing_runtime"):
                return {
                    "ok": False,
                    "code": str(solved["code"]),
                    "requiresWebview": True,
                    "message": last_reason,
                }
            continue

        csrf_token, csrf_header = _extract_csrf(html)
        action_url = urllib.parse.urljoin(DVC_BASE_URL, form_match.group(1))
        form_data = {
            "username": user,
            "password": pwd,
            "captcha": str(solved["text"]),
        }
        if csrf_token:
            form_data["_csrf"] = csrf_token

        post_headers = {"Referer": DVC_LOGIN_PAGE_URL}
        if csrf_token:
            post_headers[csrf_header] = csrf_token

        try:
            login_res = client.request("POST", action_url, headers=post_headers, form_body=form_data)
        except Exception as err:
            last_reason = f"Lỗi gửi biểu mẫu đăng nhập DVC: {err}"
            continue

        login_html = login_res.text
        if _contains_any(login_html, _VNEID_KEYWORDS) and "form_search_tdt" not in login_html:
            return {
                "ok": False,
                "code": "vneid_required",
                "requiresWebview": True,
                "message": "Cổng DVC yêu cầu xác nhận OTP / VNeID — chuyển sang Lớp 2 (WebView2).",
            }

        if _contains_any(login_html, _CREDENTIAL_ERROR_KEYWORDS):
            return {
                "ok": False,
                "code": "invalid_credentials",
                "requiresWebview": False,
                "message": "Sai tài khoản hoặc mật khẩu DVC Thuế (đã dừng ngay để tránh khóa tài khoản).",
            }

        if _contains_any(login_html, _CAPTCHA_ERROR_KEYWORDS):
            last_reason = f"Lần {attempt}: Captcha DVC chưa khớp, đang thử lại."
            continue

        # Xác minh thực sự vào được trang /tthc/tchs có `#form_search_tdt` như gdt-api.js
        try:
            verify_res = client.request("GET", DVC_SEARCH_PAGE_URL)
        except Exception as err:
            last_reason = f"Lỗi kiểm tra phiên DVC /tthc/tchs: {err}"
            continue

        verify_html = verify_res.text
        if verify_res.status_code == 200 and "/tthc/tchs" in verify_res.url and "form_search_tdt" in verify_html:
            final_csrf, final_csrf_header = _extract_csrf(verify_html)
            return {
                "ok": True,
                "layer": 1,
                "portal": "dvc",
                "cookies": dict(verify_res.cookies),
                "csrfToken": final_csrf or csrf_token,
                "csrfHeader": final_csrf_header or csrf_header,
                "accountLabel": _extract_company_name(verify_html) or user,
                "attempts": attempt,
                "captchaSource": "onnx-local",
                "message": f"Đăng nhập DVC Thuế thành công qua Lớp 1 (sau {attempt} lần).",
            }

        last_reason = f"Lần {attempt}: chưa nhận được phiên hợp lệ tại /tthc/tchs."

    return {
        "ok": False,
        "code": "dvc_login_failed",
        "requiresWebview": True,
        "message": f"{last_reason} Vui lòng đăng nhập bằng Lớp 2 (Mở WebView2 riêng cho MST).",
    }


def _extract_csrf(html: str) -> tuple[str, str]:
    token = ""
    header = "X-XSRF-TOKEN"
    m_token = _CSRF_META_TOKEN_RE.search(html)
    if m_token:
        token = m_token.group(1).strip()
    else:
        m_inp = _CSRF_INPUT_RE.search(html)
        if m_inp:
            token = m_inp.group(2).strip()
    m_header = _CSRF_META_HEADER_RE.search(html)
    if m_header:
        header = m_header.group(1).strip() or header
    return token, header


def _extract_company_name(html: str) -> str:
    m = _COMPANY_NAME_RE.search(html)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
