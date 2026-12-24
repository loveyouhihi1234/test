"""HTTP Client tra cứu & tải Hồ sơ thuế từ cổng dichvucong.gdt.gov.vn (cả DVC & Thuế điện tử).

Kế thừa 100% quy trình nghiệp vụ từ `content/hoso/gdt-api.js`:
- Đọc trang `/tthc/tchs` để nạp CSRF token (`meta[name=csrf-token]`, `meta[name=csrf-header]`),
  trường mặc định của 2 form (`#form_search_tdt` và `#form-search-advanced`) và danh mục tờ khai.
- Tra cứu TĐT bằng `POST` htmx (`keepCaptchaOnPaging=True`, `size=100`).
- Tra cứu DVC bằng `GET` htmx `/tthc/ho-so/search` (`keepCaptchaOnPaging=False`, `size=100`).
- Hỗ trợ giải Captcha ONNX cục bộ nếu cổng yêu cầu xác thực captcha cho phiên mới.
- Luôn gọi `goto_page(row.page)` trước `fetch_detail(row)` vì máy chủ GDT trả HTTP 500 nếu
  hồ sơ không nằm trên trang hiện tại.
- Khi tải tờ khai (`hoso`): gọi `validateIdTkhai` kiểm tra phản hồi `"200"`, sau đó gọi
  `POST /tthc/tchs/downloadhoso[-tdt]` / `downloadthongbao[-tdt]` kèm CSRF header và giải mã Base64.
- Bảo mật: ghim cứng tên miền `dichvucong.gdt.gov.vn` (chống SSRF), giữ Cookie thuần RAM không ghi log,
  và giới hạn kích thước giải mã Base64 tối đa 100MB/tệp.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

from core.hoso.parser import (
    PAGE_SIZE,
    SOURCES,
    iso_to_vn_date,
    parse_detail_page_html,
    parse_page_info,
    parse_search_page_html,
    parse_search_results_html,
    validate_hoso_date_range,
)

DVC_BASE_URL = "https://dichvucong.gdt.gov.vn"
ALLOWED_GDT_HOSTS = frozenset({"dichvucong.gdt.gov.vn"})
URL_SEARCH_PAGE = "/tthc/tchs"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024  # 100MB/tệp bảo vệ RAM


class HosoApiError(RuntimeError):
    def __init__(self, message: str, *, code: str = "hoso_api_error", status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass
class HttpResponse:
    status: int
    body: bytes
    headers: dict[str, str]
    final_url: str

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text())


HttpTransport = Callable[
    [str, str, dict[str, str], bytes | None, float],
    HttpResponse,
]


def _resolve_safe_gdt_url(path_or_url: str) -> str:
    """Chặn tuyệt đối SSRF: mọi yêu cầu chỉ được phép đi tới `https://dichvucong.gdt.gov.vn`."""
    raw = str(path_or_url or "").strip()
    if not raw:
        raise HosoApiError("Đường dẫn yêu cầu cổng DVC rỗng.", code="invalid_url")
    resolved = urllib.parse.urljoin(DVC_BASE_URL + "/", raw)
    parsed = urllib.parse.urlparse(resolved)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ALLOWED_GDT_HOSTS:
        raise HosoApiError(
            f"Từ chối truy cập máy chủ ngoài cổng Thuế: {parsed.hostname or raw}",
            code="blocked_host",
        )
    return resolved


def _default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> HttpResponse:
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponse(
                status=int(getattr(resp, "status", 200)),
                body=resp.read(),
                headers=resp_headers,
                final_url=str(resp.geturl() or url),
            )
    except urllib.error.HTTPError as err:
        resp_headers = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
        try:
            err_body = err.read()
        except Exception:
            err_body = b""
        return HttpResponse(
            status=int(err.code),
            body=err_body,
            headers=resp_headers,
            final_url=str(getattr(err, "url", url) or url),
        )
    except urllib.error.URLError as err:
        raise HosoApiError(f"Lỗi kết nối tới cổng dịch vụ công Thuế: {err.reason}", code="network_error") from err


def _strip_html(raw: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(raw or ""))).strip()


def _interruptible_sleep(seconds: float, stop_event: threading.Event | None) -> bool:
    """Ngủ có thể ngắt tức thì khi người dùng bấm Dừng; trả True nếu bị ngắt."""
    if seconds <= 0:
        return bool(stop_event and stop_event.is_set())
    if stop_event is not None:
        return stop_event.wait(seconds)
    time.sleep(seconds)
    return False


class GdtHosoClient:
    """Trình khách giao tiếp trực tiếp với cổng dichvucong.gdt.gov.vn cho 1 phiên công ty."""

    def __init__(
        self,
        *,
        cookies: dict[str, str] | None = None,
        csrf_token: str = "",
        csrf_header: str = "X-XSRF-TOKEN",
        onnx_solver: Any = None,
        custom_onnx_path: str = "",
        http_transport: HttpTransport | None = None,
        timeout: float = 30.0,
        page_delay_s: float = 1.0,
        file_delay_s: float = 1.2,
        row_delay_s: float = 0.8,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self._cookies: dict[str, str] = dict(cookies or {})
        self._csrf_token = str(csrf_token or "")
        self._csrf_header = str(csrf_header or "X-XSRF-TOKEN")
        self._onnx_solver = onnx_solver
        self._custom_onnx_path = str(custom_onnx_path or "")
        self._transport = http_transport or _default_http_transport
        self._timeout = float(timeout)
        self.page_delay_s = float(page_delay_s)
        self.file_delay_s = float(file_delay_s)
        self.row_delay_s = float(row_delay_s)
        self._log = on_log or (lambda _msg: None)

        self._page_meta: dict[str, Any] | None = None
        self._query_src: dict[str, Any] | None = None
        self._query_source_key: str = ""
        self._query_params: dict[str, str] | None = None
        self._current_page: int = 0

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self._cookies.items() if k and v is not None)

    def _merge_set_cookies(self, resp_headers: dict[str, str]) -> None:
        raw = resp_headers.get("set-cookie") or ""
        if not raw:
            return
        # Tách cặp key=value đầu mỗi cookie (tránh cắt nhầm dấu phẩy trong Expires)
        for part in re.split(r",(?=\s*[A-Za-z0-9_\-.]+=)", raw):
            first = part.split(";", 1)[0].strip()
            if "=" in first:
                k, v = first.split("=", 1)
                k = k.strip()
                if k:
                    self._cookies[k] = v.strip()

    def _request(
        self,
        method: str,
        path_or_url: str,
        *,
        extra_headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> HttpResponse:
        safe_url = _resolve_safe_gdt_url(path_or_url)
        headers: dict[str, str] = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
            ),
            "Accept": "*/*",
            "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
            "Referer": f"{DVC_BASE_URL}{URL_SEARCH_PAGE}",
            "Origin": DVC_BASE_URL,
        }
        cookie_str = self._cookie_header()
        if cookie_str:
            headers["Cookie"] = cookie_str
        if extra_headers:
            headers.update(extra_headers)

        resp = self._transport(method.upper(), safe_url, headers, body, self._timeout)
        self._merge_set_cookies(resp.headers)
        return resp

    def _csrf_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = dict(extra or {})
        token = self._csrf_token or (self._page_meta or {}).get("csrfToken") or ""
        header_name = self._csrf_header or (self._page_meta or {}).get("csrfHeader") or "X-XSRF-TOKEN"
        if token:
            h[header_name] = token
        return h

    def load_search_page(self, *, force: bool = False) -> dict[str, Any]:
        """Tải ngầm trang `/tthc/tchs` để xác nhận phiên đăng nhập và nạp CSRF/form/tờ khai."""
        if self._page_meta and self._page_meta.get("ready") and not force:
            return self._page_meta

        resp = self._request("GET", URL_SEARCH_PAGE)
        final_path = urllib.parse.urlparse(resp.final_url).path
        if resp.status != 200 or not final_path.startswith(URL_SEARCH_PAGE):
            self._page_meta = None
            raise HosoApiError(
                "Chưa đăng nhập dichvucong.gdt.gov.vn hoặc phiên Cookie đã hết hạn — hãy đăng nhập lại (Lớp 1/2/3).",
                code="session_expired",
                status=resp.status,
            )

        meta = parse_search_page_html(resp.text())
        if not meta.get("ready"):
            self._page_meta = None
            raise HosoApiError(
                "Phiên DVC chưa truy cập được trang tra cứu /tthc/tchs (cổng chuyển về trang đăng nhập).",
                code="session_expired",
                status=resp.status,
            )

        if meta.get("csrfToken"):
            self._csrf_token = str(meta["csrfToken"])
        if meta.get("csrfHeader"):
            self._csrf_header = str(meta["csrfHeader"])
        self._page_meta = meta
        return meta

    def get_session_info(self, *, refresh: bool = False) -> dict[str, Any]:
        try:
            meta = self.load_search_page(force=refresh)
            return {
                "ready": True,
                "company": meta.get("company"),
                "mst": meta.get("mst"),
                "toKhai": meta.get("toKhai") or [],
            }
        except HosoApiError as err:
            return {
                "ready": False,
                "company": None,
                "mst": None,
                "toKhai": [],
                "error": str(err),
            }

    def _try_solve_search_captcha(self, meta: dict[str, Any]) -> str:
        """Thử tải ảnh captcha trên trang `/tthc/tchs` và giải cục bộ bằng ONNX nếu có."""
        if self._onnx_solver is None:
            return ""
        img_src = str(meta.get("captchaImgSrc") or "/tthc/captcha").strip()
        try:
            resp = self._request("GET", img_src)
            if resp.status != 200 or not resp.body:
                return ""
            solved = self._onnx_solver.solve_bytes(resp.body, custom_model_path=self._custom_onnx_path)
            if isinstance(solved, dict):
                return str(solved.get("text") or "").strip()
            return str(solved or "").strip()
        except Exception:
            return ""

    def _build_params(
        self,
        source: str,
        *,
        tu_ngay: str,
        den_ngay: str,
        ma_to_khai: str = "",
        captcha: str = "",
        force_reload_page: bool = True,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        src_key = str(source or "dvc").strip().lower()
        src = SOURCES.get(src_key)
        if not src:
            raise HosoApiError(f"Nguồn tra cứu không hợp lệ: {source}", code="invalid_source")
        meta = self.load_search_page(force=force_reload_page)
        form_info = (meta.get("forms") or {}).get(src["form_id"]) or {}
        params = dict(form_info.get("defaults") or {})
        params[src["fields"]["tuNgay"]] = iso_to_vn_date(tu_ngay)
        params[src["fields"]["denNgay"]] = iso_to_vn_date(den_ngay)
        params[src["fields"]["maToKhai"]] = str(ma_to_khai or "")
        params["captcha"] = str(captcha or "")
        params["page"] = "1"
        params["size"] = str(PAGE_SIZE)
        return src, params

    def _run_query(self, src: dict[str, Any], params: dict[str, str]) -> str:
        meta = self.load_search_page(force=False)
        encoded = urllib.parse.urlencode(params)
        if src["method"] == "GET":
            headers = self._csrf_headers({"HX-Request": "true"})
            resp = self._request("GET", f"{src['url']}?{encoded}", extra_headers=headers)
        else:
            form_info = (meta.get("forms") or {}).get(src["form_id"]) or {}
            action = str(form_info.get("action") or "/tthc/tchs/search-tdt")
            headers = self._csrf_headers(
                {
                    "HX-Request": "true",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                }
            )
            resp = self._request("POST", action, extra_headers=headers, body=encoded.encode("utf-8"))

        html = resp.text()
        if resp.status >= 400:
            msg = _strip_html(html)[:200] or "Mã captcha không chính xác"
            raise HosoApiError(msg, code="query_error", status=resp.status)
        return html

    def _query_page(self, page: int) -> str:
        if self._query_src is None or self._query_params is None:
            raise HosoApiError("Chưa có truy vấn tra cứu trước đó.", code="missing_query")
        self._query_params["page"] = str(page)
        if page > 1 and not self._query_src["keep_captcha_on_paging"]:
            self._query_params["captcha"] = ""
        html = self._run_query(self._query_src, self._query_params)
        self._current_page = int(page)
        return html

    def restore_query(
        self,
        *,
        source: str,
        tu_ngay: str,
        den_ngay: str,
        ma_to_khai: str = "",
        captcha: str = "",
    ) -> None:
        """Khôi phục ngữ cảnh truy vấn để `goto_page` hoạt động khi tải lại từ hàng đã lưu."""
        src_key = str(source or "dvc").strip().lower()
        src = SOURCES.get(src_key)
        if not src:
            raise HosoApiError(f"Nguồn tra cứu không hợp lệ: {source}", code="invalid_source")
        effective_captcha = captcha if src["keep_captcha_on_paging"] else ""
        src, params = self._build_params(
            src_key,
            tu_ngay=tu_ngay,
            den_ngay=den_ngay,
            ma_to_khai=ma_to_khai,
            captcha=effective_captcha,
            force_reload_page=True,
        )
        self._query_src = src
        self._query_source_key = src_key
        self._query_params = params
        self._current_page = 0

    def goto_page(self, page: int, *, force: bool = False) -> bool:
        """Chuyển trang hiện tại phía máy chủ (bắt buộc trước khi gọi `fetch_detail`)."""
        if self._current_page == page and not force:
            return True
        if self._query_src is None or self._query_params is None:
            return False
        html = self._query_page(page)
        info = parse_page_info(html)
        return bool(info) and (info["page"] is None or info["page"] == page)

    def search(
        self,
        *,
        source: str = "dvc",
        tu_ngay: str,
        den_ngay: str,
        ma_to_khai: str = "",
        captcha: str = "",
        max_captcha_retries: int = 3,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Tra cứu toàn bộ các trang hồ sơ thuế theo nguồn DVC hoặc TĐT."""
        src_key = str(source or "dvc").strip().lower()
        ok_range, range_err = validate_hoso_date_range(src_key, tu_ngay, den_ngay)
        if not ok_range:
            raise HosoApiError(range_err, code="invalid_date_range")

        src, params = self._build_params(
            src_key,
            tu_ngay=tu_ngay,
            den_ngay=den_ngay,
            ma_to_khai=ma_to_khai,
            captcha=captcha,
            force_reload_page=True,
        )
        self._query_src = None
        self._query_params = None
        self._current_page = 0

        # Thử tra cứu (nếu cổng đòi captcha và có ONNX solver cục bộ thì tự giải lại tối đa 3 lần)
        first_html = ""
        parsed_first: dict[str, Any] | None = None
        attempt = 0
        while True:
            if stop_event and stop_event.is_set():
                return {"rows": [], "total": 0, "stopped": True, "meta": self._page_meta or {}}
            attempt += 1
            try:
                first_html = self._run_query(src, params)
                parsed_first = parse_search_results_html(first_html, src_key, page=1)
                if not parsed_first.get("captchaError"):
                    break
                err_msg = "Mã captcha tra cứu không chính xác"
            except HosoApiError as err:
                err_msg = str(err)
                if err.status not in (400,) and "captcha" not in err_msg.lower():
                    raise

            if attempt >= max_captcha_retries or self._onnx_solver is None:
                raise HosoApiError(err_msg, code="captcha_invalid", status=400)
            solved = self._try_solve_search_captcha(self._page_meta or {})
            if not solved:
                raise HosoApiError(err_msg, code="captcha_invalid", status=400)
            params["captcha"] = solved
            self._log(f"Đang thử lại tra cứu {src_key.upper()} lần {attempt + 1} với Captcha ONNX cục bộ...")

        self._query_src = src
        self._query_source_key = src_key
        self._query_params = params
        self._current_page = 1

        assert parsed_first is not None
        info = parsed_first.get("pageInfo")
        if not info:
            return {
                "rows": parsed_first.get("rows") or [],
                "total": len(parsed_first.get("rows") or []),
                "stopped": False,
                "meta": self._page_meta or {},
            }

        all_rows: list[dict[str, Any]] = []
        pages = int(info["pages"])
        total = int(info["total"])

        for p in range(1, pages + 1):
            if stop_event and stop_event.is_set():
                return {"rows": all_rows, "total": total, "stopped": True, "meta": self._page_meta or {}}
            if p == 1:
                page_parsed = parsed_first
            else:
                if _interruptible_sleep(self.page_delay_s, stop_event):
                    return {"rows": all_rows, "total": total, "stopped": True, "meta": self._page_meta or {}}
                html_p = self._query_page(p)
                page_parsed = parse_search_results_html(html_p, src_key, page=p)

            all_rows.extend(page_parsed.get("rows") or [])
            if on_progress:
                on_progress({"page": p, "pages": pages, "count": len(all_rows), "total": total})

        return {
            "rows": all_rows,
            "total": total,
            "stopped": False,
            "meta": self._page_meta or {},
        }

    def fetch_detail(self, row: dict[str, Any]) -> dict[str, Any]:
        """Lấy trang chi tiết hồ sơ `/tthc/tchs/files/detail/{maHoSo}?loai={loai}`."""
        ma_ho_so = urllib.parse.quote(str(row.get("maHoSo") or ""), safe="")
        loai = urllib.parse.quote(str(row.get("loai") or ""), safe="")
        url = f"/tthc/tchs/files/detail/{ma_ho_so}?loai={loai}"
        resp = self._request("GET", url)
        if resp.status != 200:
            raise HosoApiError(
                f"Trang chi tiết hồ sơ lỗi HTTP {resp.status}",
                code="detail_http_error",
                status=resp.status,
            )
        return parse_detail_page_html(resp.text(), default_loai=str(row.get("loai") or ""))

    def download_file(self, file_entry: dict[str, Any]) -> dict[str, Any]:
        """Tải 1 tệp tờ khai (`hoso`) hoặc thông báo (`thongbao`) và giải mã Base64 an toàn."""
        self.load_search_page(force=False)
        kind = str(file_entry.get("kind") or "hoso")
        fid = str(file_entry.get("id") or "")
        loai = str(file_entry.get("loai") or "")
        is_tdt = bool(file_entry.get("tdt"))

        if not fid:
            raise HosoApiError("Thiếu mã tệp tải xuống từ cổng Thuế.", code="missing_file_id")

        if kind == "hoso":
            q_id = urllib.parse.quote(fid, safe="")
            v_resp = self._request("GET", f"/tthc/tchs/validateIdTkhai?idTKhai={q_id}")
            v_text = v_resp.text().replace('"', "").strip()
            if v_resp.status != 200 or v_text != "200":
                raise HosoApiError(
                    "Mã tờ khai không hợp lệ hoặc phiên DVC đã hết hạn.",
                    code="validate_failed",
                    status=v_resp.status,
                )
            url = (
                f"/tthc/tchs/downloadhoso-tdt?loaiTraCuu={urllib.parse.quote(loai, safe='')}"
                if is_tdt
                else "/tthc/tchs/downloadhoso"
            )
            payload_obj: dict[str, Any] = {"maHoSo": fid}
        else:
            url = (
                f"/tthc/tchs/downloadthongbao-tdt?loaiTraCuu={urllib.parse.quote(loai, safe='')}"
                if is_tdt
                else "/tthc/tchs/downloadthongbao"
            )
            payload_obj = {"idTbao": fid, "loaiTBao": ""}

        headers = self._csrf_headers({"Content-Type": "application/json"})
        body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        resp = self._request("POST", url, extra_headers=headers, body=body)
        try:
            data = resp.json() if resp.body else {}
        except Exception:
            data = {}

        msg = str(data.get("error") or data.get("message") or "")
        if re.search(r"Không tìm thấy hồ sơ", msg, re.IGNORECASE):
            raise HosoApiError(
                "Cổng thuế không còn lưu file này (tải trực tiếp trên cổng cũng báo lỗi).",
                code="file_not_found_on_portal",
                status=resp.status,
            )
        content_b64 = str(data.get("content") or "")
        if resp.status >= 400 or not content_b64:
            label = "tờ khai" if kind == "hoso" else "thông báo"
            raise HosoApiError(
                msg or f"Tải {label} lỗi HTTP {resp.status}",
                code="download_failed",
                status=resp.status,
            )

        # Kiểm tra trần kích thước trước khi giải mã Base64 để bảo vệ bộ nhớ RAM
        if len(content_b64) > (MAX_DOWNLOAD_BYTES * 4 // 3) + 1024:
            raise HosoApiError("Tệp trả về vượt quá giới hạn an toàn 100MB.", code="file_too_large")
        try:
            raw_bytes = base64.b64decode(content_b64, validate=False)
        except Exception as err:
            raise HosoApiError(f"Nội dung Base64 của tệp bị hỏng: {err}", code="invalid_base64") from err

        if len(raw_bytes) > MAX_DOWNLOAD_BYTES:
            raise HosoApiError("Tệp giải mã vượt quá giới hạn an toàn 100MB.", code="file_too_large")

        return {
            "bytes": raw_bytes,
            "fileName": str(data.get("fileName") or ""),
            "fileType": str(data.get("fileType") or "application/octet-stream"),
        }
