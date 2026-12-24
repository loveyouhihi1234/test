"""Trình khách API Hóa đơn điện tử (`hoadondientu.gdt.gov.vn`) — bảo toàn 100% logic chống 403/429 từ `hddt-api.js`.

Tính năng cốt lõi:
- Đủ bộ header bắt buộc chống 403 (`Authorization: Bearer`, `Accept-Language: vi`, `request-id`, `Action`, `End-Point`).
- Cắt khoảng ngày an toàn theo tháng dương lịch cho `query` (HĐĐT thường) và 10 ngày/đoạn cho `sco-query` (Máy tính tiền POS).
- `PAGE_SIZE = 50` (tránh lỗi HTTP 500 khi `size=100`).
- Giải Captcha SVG cục bộ (Tầng 1 + Tầng 2 `BANG_SVG`) tự động cho mỗi trang `sco-query`.
- Điều tiết tốc độ thích ứng (`2.0s` -> nhân đôi tối đa `8.0s` khi gặp 429, hồi phục sau `20` lượt OK; thang chờ `[5, 15, 30, 60]s`).
- Chế độ kiên nhẫn (`patient=True`) cho `/detail` và `/export-xml`: thử lại bền bỉ lỗi mạng/500/429 (ngắt ngay khi bấm Dừng hoặc gặp 401 / lỗi vĩnh viễn).
- Giải nén ZIP an toàn (chống Zip Slip `..`, giới hạn số tệp/dung lượng, giữ nguyên từng byte `invoice.xml` gốc cho iTaxViewer)
  và tự động tách + lưu bộ đệm 2 ảnh nền Trống đồng (`viewinvoice-bg.jpg`, `sign-check.jpg`) vào `assets/` từ gói ZIP đầu tiên.
- Kiểm tra danh sách doanh nghiệp rủi ro / hóa đơn bất hợp pháp (BHP) công khai có cache 24h trong SQLite `bhp_cache`.
"""

from __future__ import annotations

import calendar
import io
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from core.captcha.svg_solver import SvgCaptchaSolver
from core.config import get_assets_dir

try:
    import requests as _requests  # type: ignore
except Exception:  # pragma: no cover - container chỉ có stdlib
    _requests = None

HDDT_BASE_URL = "https://hoadondientu.gdt.gov.vn/api"
PAGE_SIZE = 50
DELAY_SEC = 2.0
MAX_GAP_SEC = 8.0
RECOVERY_OK_COUNT = 20
LIMIT_WAIT_LADDER = (5.0, 15.0, 30.0, 60.0)
BHP_FRESH_MS = 24 * 60 * 60 * 1000
BHP_BATCH_SIZE = 40

MAX_ZIP_ENTRIES = 64
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 32 * 1024 * 1024  # 32 MB cho 1 hóa đơn

PERMANENT_ERROR_RE = re.compile(
    r"không tồn tại|khong ton tai|not found|không có dữ liệu|khong co du lieu|không được phép|không có quyền",
    re.IGNORECASE,
)

# Ánh xạ mã tên hóa đơn gốc khi cần tải bản gốc ngoài khoảng ngày
_ASSET_IMAGE_NAMES = ("viewinvoice-bg.jpg", "sign-check.jpg")


class HddtApiError(RuntimeError):
    """Ngoại lệ chuẩn hóa cho các lỗi gọi API cổng Hóa đơn điện tử."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        code: str = "api_error",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.retryable = retryable


@dataclass
class HttpResponseData:
    status: int
    headers: dict[str, str]
    body: bytes


HttpTransport = Callable[[str, str, dict[str, str], float], HttpResponseData]


def _default_http_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    timeout_sec: float,
) -> HttpResponseData:
    if _requests is not None:
        resp = _requests.request(method, url, headers=headers, timeout=timeout_sec)
        return HttpResponseData(
            status=int(resp.status_code),
            headers={k.lower(): v for k, v in resp.headers.items()},
            body=resp.content or b"",
        )

    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return HttpResponseData(
                status=int(resp.status),
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=resp.read(),
            )
    except urllib.error.HTTPError as err:
        body = b""
        try:
            body = err.read() or b""
        except Exception:
            pass
        hdrs = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
        return HttpResponseData(status=int(err.code), headers=hdrs, body=body)


def parse_date_flex(value: str) -> date:
    """Chấp nhận cả `YYYY-MM-DD` (UI Desktop) lẫn `DD/MM/YYYY` (Extension gốc)."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        y, m, d = text.split("-")
        return date(int(y), int(m), int(d))
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        d, m, y = text.split("/")
        return date(int(y), int(m), int(d))
    raise ValueError(f"Định dạng ngày không hợp lệ: {value!r}")


def format_vn_date(d: date) -> str:
    return f"{d.day:02d}/{d.month:02d}/{d.year:04d}"


def split_months(from_date: str, to_date: str) -> list[tuple[str, str]]:
    """Cắt khoảng ngày theo từng tháng dương lịch — chuẩn 1-1 `splitMonths` trong `hddt-api.js`."""
    start = parse_date_flex(from_date)
    end = parse_date_flex(to_date)
    if start > end:
        raise ValueError("Ngày bắt đầu không được lớn hơn ngày kết thúc.")
    chunks: list[tuple[str, str]] = []
    cur = start
    while cur <= end:
        last_day = calendar.monthrange(cur.year, cur.month)[1]
        month_end = date(cur.year, cur.month, last_day)
        chunk_end = end if month_end > end else month_end
        chunks.append((format_vn_date(cur), format_vn_date(chunk_end)))
        cur = chunk_end + timedelta(days=1)
    return chunks


def split_days(from_date: str, to_date: str, span_days: int = 10) -> list[tuple[str, str]]:
    """Cắt khoảng ngày theo từng đoạn `span_days` ngày (10 ngày cho Máy tính tiền `sco-query`)."""
    start = parse_date_flex(from_date)
    end = parse_date_flex(to_date)
    if start > end:
        raise ValueError("Ngày bắt đầu không được lớn hơn ngày kết thúc.")
    span = max(1, int(span_days))
    chunks: list[tuple[str, str]] = []
    cur = start
    while cur <= end:
        chunk_end = cur + timedelta(days=span - 1)
        if chunk_end > end:
            chunk_end = end
        chunks.append((format_vn_date(cur), format_vn_date(chunk_end)))
        cur = chunk_end + timedelta(days=1)
    return chunks


def normalize_invoice_key(row: dict[str, Any]) -> str:
    """Khóa định danh duy nhất cho 1 hóa đơn (khớp `rowKey` của Extension gốc)."""
    return "|".join(
        [
            str(row.get("nbmst") or "").strip(),
            str(row.get("khmshdon") or "").strip(),
            str(row.get("khhdon") or "").strip(),
            str(row.get("shdon") or "").strip(),
            str(row.get("ep") or ("sco-query" if row.get("form") == "pos" else "query")).strip(),
        ]
    )


def safe_extract_invoice_zip(
    zip_bytes: bytes,
    *,
    assets_dir: Path | None = None,
) -> dict[str, Any]:
    """Giải nén gói `.zip` từ `/export-xml` hoàn toàn trên RAM, chống Zip Slip và giữ nguyên byte XML gốc.

    Đồng thời tự động tách & lưu 2 ảnh nền Trống đồng (`viewinvoice-bg.jpg`, `sign-check.jpg`) vào `assets_dir`
    nếu chúng có trong gói ZIP và chưa tồn tại trên đĩa.
    """
    if not zip_bytes or not zip_bytes.startswith(b"PK"):
        raise ValueError("Dữ liệu trả về không phải tệp ZIP hợp lệ.")

    files: dict[str, bytes] = {}
    xml_bytes: bytes | None = None
    html_text: str | None = None
    cached_assets: list[str] = []

    target_assets_dir = Path(assets_dir) if assets_dir is not None else get_assets_dir()

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"Gói ZIP vượt quá giới hạn an toàn ({MAX_ZIP_ENTRIES} tệp).")

        # Lượt 1: Kiểm tra an toàn TOÀN BỘ đường dẫn & dung lượng trước khi đọc/ghi bất kỳ byte nào
        validated_entries: list[tuple[zipfile.ZipInfo, str, str]] = []
        total_size = 0
        for info in infos:
            if info.is_dir():
                continue

            raw_name = info.filename.replace("\\", "/")
            # Chống Zip Slip: cấm đường dẫn tuyệt đối, ổ đĩa Windows, hoặc leo thư mục `..`
            if raw_name.startswith("/") or ":" in raw_name.split("/")[0]:
                raise ValueError(f"Phát hiện đường dẫn nguy hiểm trong ZIP: {info.filename!r}")
            parts = [p for p in raw_name.split("/") if p not in ("", ".")]
            if not parts or any(p == ".." for p in parts):
                raise ValueError(f"Phát hiện Zip Slip trong ZIP: {info.filename!r}")
            safe_rel = "/".join(parts)

            total_size += max(0, int(info.file_size))
            if total_size > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
                raise ValueError("Gói ZIP hóa đơn vượt quá dung lượng giải nén tối đa cho phép (32MB).")

            validated_entries.append((info, safe_rel, parts[-1].lower()))

        # Lượt 2: Chỉ giải nén & cache ảnh nền khi toàn bộ gói ZIP đã đạt kiểm tra an toàn
        actual_total = 0
        for info, safe_rel, lower_base in validated_entries:
            data = zf.read(info)
            actual_total += len(data)
            if actual_total > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
                raise ValueError("Tệp bên trong ZIP vượt quá dung lượng cho phép.")

            files[safe_rel] = data

            # Giữ NGUYÊN từng byte của invoice.xml (không giải mã rồi ghi lại để bảo toàn chữ ký số iTaxViewer)
            if lower_base.endswith(".xml") and (xml_bytes is None or lower_base == "invoice.xml"):
                xml_bytes = data
            elif lower_base.endswith(".html") and (html_text is None or lower_base == "invoice.html"):
                html_text = data.decode("utf-8", errors="replace")

            # Tự động tách & cache ảnh nền Trống đồng và dấu tick xanh từ gói ZIP đầu tiên
            if lower_base in _ASSET_IMAGE_NAMES and data:
                try:
                    target_assets_dir.mkdir(parents=True, exist_ok=True)
                    dest = target_assets_dir / lower_base
                    if not dest.is_file() or dest.stat().st_size == 0:
                        dest.write_bytes(data)
                        cached_assets.append(lower_base)
                except OSError:
                    pass

    return {
        "files": files,
        "xml_bytes": xml_bytes,
        "html_text": html_text,
        "cached_assets": cached_assets,
    }


def _interruptible_sleep(seconds: float, stop_event: threading.Event | None) -> bool:
    """Ngủ có thể ngắt tức thì khi `stop_event` được bật. Trả True nếu đã bị dừng."""
    if seconds <= 0:
        return bool(stop_event and stop_event.is_set())
    if stop_event is None:
        time.sleep(seconds)
        return False
    return stop_event.wait(timeout=seconds)


class HddtApiClient:
    """Trình khách gọi API cổng `hoadondientu.gdt.gov.vn` chuẩn chống 403/429 + hỗ trợ kiểm thử độc lập."""

    def __init__(
        self,
        *,
        token: str = "",
        base_url: str = HDDT_BASE_URL,
        http_transport: HttpTransport | None = None,
        svg_solver: SvgCaptchaSolver | None = None,
        sleep_fn: Callable[[float, threading.Event | None], bool] | None = None,
        min_gap_sec: float = DELAY_SEC,
        max_gap_sec: float = MAX_GAP_SEC,
        assets_dir: Path | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.token = str(token or "").strip()
        if self.token.lower().startswith("bearer "):
            self.token = self.token[7:].strip()
        self.base_url = base_url.rstrip("/")
        self._transport = http_transport or _default_http_transport
        self._svg_solver = svg_solver or SvgCaptchaSolver()
        self._sleep = sleep_fn or _interruptible_sleep
        self._assets_dir = Path(assets_dir) if assets_dir is not None else get_assets_dir()
        self._on_log = on_log or (lambda _msg: None)

        self._rate_lock = threading.Lock()
        self._base_gap = max(0.0, float(min_gap_sec))
        self._gap = self._base_gap
        self._max_gap = max(self._base_gap, float(max_gap_sec))
        self._last_req_ts = 0.0
        self._ok_streak = 0

    def _build_headers(
        self,
        *,
        action: str = "",
        endpoint: str = "/tra-cuu/tra-cuu-hoa-don",
        auth: bool = True,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "vi",
            "request-id": str(uuid.uuid4()),
            "Action": urllib.parse.quote(action or "", safe=""),
            "End-Point": endpoint or "/tra-cuu/tra-cuu-hoa-don",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra:
            headers.update(extra)
        return headers

    def _pace_before_request(self, stop_event: threading.Event | None) -> None:
        with self._rate_lock:
            now = time.monotonic()
            wait_sec = self._gap - (now - self._last_req_ts) if self._last_req_ts > 0 else 0.0
        if wait_sec > 0:
            if self._sleep(wait_sec, stop_event):
                raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
        with self._rate_lock:
            self._last_req_ts = time.monotonic()

    def _record_ok(self) -> None:
        with self._rate_lock:
            self._ok_streak += 1
            if self._ok_streak >= RECOVERY_OK_COUNT and self._gap > self._base_gap:
                self._gap = max(self._base_gap, self._gap / 2.0)
                self._ok_streak = 0

    def _record_rate_limit(self, attempt: int, retry_after_header: str = "") -> float:
        with self._rate_lock:
            self._ok_streak = 0
            if self._gap <= 0:
                self._gap = 0.0
            else:
                self._gap = min(self._max_gap, self._gap * 2.0)

        wait_sec = LIMIT_WAIT_LADDER[min(attempt, len(LIMIT_WAIT_LADDER) - 1)]
        if retry_after_header:
            try:
                parsed = float(retry_after_header.strip())
                if parsed > 0:
                    wait_sec = min(120.0, parsed)
            except ValueError:
                pass
        return wait_sec

    @staticmethod
    def _extract_error_message(body: bytes) -> str:
        try:
            text = body.decode("utf-8", errors="replace").strip()
            if text.startswith("{"):
                data = json.loads(text)
                if isinstance(data, dict):
                    return str(data.get("message") or data.get("error") or text[:240])
            return text[:240]
        except Exception:
            return ""

    def request_raw(
        self,
        path: str,
        *,
        action: str = "",
        endpoint: str = "/tra-cuu/tra-cuu-hoa-don",
        auth: bool = True,
        expect_json: bool = True,
        timeout_sec: float = 30.0,
        retries: int = 3,
        patient: bool = False,
        extra_headers: dict[str, str] | None = None,
        stop_event: threading.Event | None = None,
    ) -> Any:
        """Gọi API có bảo vệ 403/429, phát hiện trang HTML lỗi trả HTTP 200 và hỗ trợ `patient=True`."""
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        attempt = 0
        limit_hits = 0

        while True:
            if stop_event and stop_event.is_set():
                raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")

            self._pace_before_request(stop_event)
            headers = self._build_headers(
                action=action,
                endpoint=endpoint,
                auth=auth,
                extra=extra_headers,
            )

            try:
                resp = self._transport("GET", url, headers, timeout_sec)
            except Exception as err:
                if patient or attempt < retries:
                    attempt += 1
                    wait = min(15.0, 1.5 * attempt)
                    self._on_log(f"Lỗi mạng tạm thời ({err}) — thử lại lần {attempt} sau {wait:.1f}s...")
                    if self._sleep(wait, stop_event):
                        raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                    continue
                raise HddtApiError(f"Lỗi kết nối tới cổng Hóa đơn điện tử: {err}", code="network_error") from err

            status = resp.status
            ctype = resp.headers.get("content-type", "").lower()

            if status == 401:
                raise HddtApiError(
                    "Phiên đăng nhập HĐĐT đã hết hạn (HTTP 401). Vui lòng đăng nhập lại.",
                    status=401,
                    code="unauthorized",
                )

            if status == 429:
                wait = self._record_rate_limit(limit_hits, resp.headers.get("retry-after", ""))
                limit_hits += 1
                self._on_log(f"Cổng Thuế giới hạn tốc độ (429) — tự giảm nhịp và chờ {wait:.0f}s...")
                if self._sleep(wait, stop_event):
                    raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                continue

            if status == 403:
                msg = self._extract_error_message(resp.body)
                if PERMANENT_ERROR_RE.search(msg):
                    raise HddtApiError(msg or "Không có quyền truy cập (403).", status=403, code="forbidden")
                if patient or attempt < retries:
                    attempt += 1
                    wait = min(15.0, 2.0 * attempt)
                    if self._sleep(wait, stop_event):
                        raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                    continue
                raise HddtApiError(msg or "Bị cổng Thuế từ chối (HTTP 403).", status=403, code="forbidden")

            if status >= 500 or status in (408, 425):
                if patient or attempt < retries:
                    attempt += 1
                    wait = min(15.0, 1.8 * attempt)
                    self._on_log(f"Cổng Thuế bận (HTTP {status}) — thử lại lần {attempt} sau {wait:.1f}s...")
                    if self._sleep(wait, stop_event):
                        raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                    continue
                raise HddtApiError(f"Máy chủ cổng Thuế báo lỗi HTTP {status}.", status=status, code="server_error")

            if status >= 400:
                msg = self._extract_error_message(resp.body)
                if not PERMANENT_ERROR_RE.search(msg) and attempt < retries and status == 400:
                    attempt += 1
                    if self._sleep(min(8.0, 1.5 * attempt), stop_event):
                        raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                    continue
                raise HddtApiError(msg or f"Yêu cầu thất bại (HTTP {status}).", status=status, code="bad_request")

            # HTTP 200 OK
            if expect_json:
                if "text/html" in ctype or resp.body.lstrip().startswith(b"<"):
                    if patient or attempt < retries:
                        attempt += 1
                        wait = min(15.0, 2.0 * attempt)
                        self._on_log("Cổng Thuế trả trang HTML thay vì JSON — đang thử lại...")
                        if self._sleep(wait, stop_event):
                            raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                        continue
                    raise HddtApiError("Cổng Thuế trả trang HTML bảo trì thay vì JSON.", status=200, code="html_page")
                try:
                    data = json.loads(resp.body.decode("utf-8"))
                except Exception as err:
                    if patient or attempt < retries:
                        attempt += 1
                        if self._sleep(min(15.0, 2.0 * attempt), stop_event):
                            raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                        continue
                    raise HddtApiError(f"JSON trả về không hợp lệ: {err}", status=200, code="invalid_json") from err
                self._record_ok()
                return data

            self._record_ok()
            return resp.body

    def solve_portal_svg_captcha(self, *, stop_event: threading.Event | None = None) -> tuple[str, str]:
        """Lấy và giải Captcha SVG cục bộ (Tầng 1 + Tầng 2) cho tra cứu `sco-query` (Máy tính tiền)."""
        for _ in range(5):
            data = self.request_raw(
                "/captcha",
                action="Lấy mã xác thực",
                auth=False,
                expect_json=True,
                timeout_sec=20.0,
                retries=2,
                stop_event=stop_event,
            )
            ckey = str((data or {}).get("key") or "")
            svg = str((data or {}).get("content") or "")
            if not ckey or not svg:
                continue
            res = self._svg_solver.solve(svg)
            if res.ok and res.text:
                return ckey, res.text
        raise HddtApiError("Không giải được Captcha SVG cho tra cứu Máy tính tiền sau 5 lần thử.", code="captcha_failed")

    def search_invoices(
        self,
        *,
        kind: str,
        form: str,
        from_date: str,
        to_date: str,
        adj_only: bool = False,
        stop_event: threading.Event | None = None,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Tra cứu danh sách hóa đơn theo loại (`purchase`|`sold`/`sale`) và hình thức (`hddt`|`pos`/`mtt`)."""
        api_kind = "sold" if kind in ("sold", "sale") else "purchase"
        is_pos = form in ("pos", "mtt", "sco-query")
        ep = "sco-query" if is_pos else "query"
        chunks = split_days(from_date, to_date, 10) if is_pos else split_months(from_date, to_date)
        timeout = 90.0 if is_pos else 30.0
        retries = 2 if is_pos else 3

        rows: list[dict[str, Any]] = []
        seen: set[str] = set()

        for c_idx, (tu, den) in enumerate(chunks, start=1):
            if stop_event and stop_event.is_set():
                raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")

            search_parts = [
                f"tdlap=ge={tu}T00:00:00",
                f"tdlap=le={den}T23:59:59",
            ]
            if is_pos and api_kind == "purchase":
                search_parts.append("ttxly==8")
            if adj_only:
                search_parts.append("tthai=in=(2,3,4,5,6)")
            search_expr = ";".join(search_parts)

            state_token = ""
            page_no = 0
            while True:
                if stop_event and stop_event.is_set():
                    raise HddtApiError("Đã dừng theo yêu cầu người dùng.", code="stopped")
                page_no += 1

                params: dict[str, str] = {
                    "sort": "tdlap:desc",
                    "size": str(PAGE_SIZE),
                    "search": search_expr,
                }
                if state_token:
                    params["state"] = state_token

                extra_headers: dict[str, str] | None = None
                if is_pos:
                    ckey, cvalue = self.solve_portal_svg_captcha(stop_event=stop_event)
                    params["ckey"] = ckey
                    params["cvalue"] = cvalue
                    extra_headers = {"ckey": ckey, "cvalue": cvalue}

                qs = urllib.parse.urlencode(params, safe="=;:(),/")
                path = f"/{ep}/invoices/{api_kind}?{qs}"
                act = f"Tra cứu hóa đơn {'bán ra' if api_kind == 'sold' else 'mua vào'}"

                if on_progress:
                    on_progress(
                        f"Đang tra cứu đoạn {c_idx}/{len(chunks)} ({tu} → {den}), trang {page_no}...",
                        len(rows),
                    )

                # Nếu sco-query báo sai captcha ở HTTP 400/403, tự giải lại 1 lần
                try:
                    data = self.request_raw(
                        path,
                        action=act,
                        expect_json=True,
                        timeout_sec=timeout,
                        retries=retries,
                        extra_headers=extra_headers,
                        stop_event=stop_event,
                    )
                except HddtApiError as err:
                    if is_pos and err.status in (400, 403) and "captcha" in str(err).lower():
                        ckey, cvalue = self.solve_portal_svg_captcha(stop_event=stop_event)
                        params["ckey"] = ckey
                        params["cvalue"] = cvalue
                        qs = urllib.parse.urlencode(params, safe="=;:(),/")
                        data = self.request_raw(
                            f"/{ep}/invoices/{api_kind}?{qs}",
                            action=act,
                            expect_json=True,
                            timeout_sec=timeout,
                            retries=retries,
                            extra_headers={"ckey": ckey, "cvalue": cvalue},
                            stop_event=stop_event,
                        )
                    else:
                        raise

                datas = (data or {}).get("datas") or []
                for item in datas:
                    if not isinstance(item, dict):
                        continue
                    enriched = dict(item)
                    enriched["kind"] = api_kind
                    enriched["form"] = "pos" if is_pos else "hddt"
                    enriched["ep"] = ep
                    key = normalize_invoice_key(enriched)
                    enriched["_key"] = key
                    if key not in seen:
                        seen.add(key)
                        rows.append(enriched)

                next_state = str((data or {}).get("state") or "")
                if not next_state or next_state == state_token or len(datas) < PAGE_SIZE:
                    break
                state_token = next_state

        return rows

    def fetch_invoice_detail(
        self,
        row: dict[str, Any],
        *,
        patient: bool = True,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Tải JSON chi tiết hóa đơn (`/detail`), dùng cho HĐ không mã (`ttxly === 6`) hoặc fallback XML."""
        ep = str(row.get("ep") or ("sco-query" if row.get("form") == "pos" else "query"))
        params = urllib.parse.urlencode(
            {
                "nbmst": str(row.get("nbmst") or ""),
                "khhdon": str(row.get("khhdon") or ""),
                "shdon": str(row.get("shdon") or ""),
                "khmshdon": str(row.get("khmshdon") or ""),
            }
        )
        data = self.request_raw(
            f"/{ep}/invoices/detail?{params}",
            action="Xem chi tiết hóa đơn",
            expect_json=True,
            timeout_sec=45.0,
            retries=3,
            patient=patient,
            stop_event=stop_event,
        )
        return data if isinstance(data, dict) else {}

    def fetch_invoice_zip(
        self,
        row: dict[str, Any],
        *,
        patient: bool = True,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any] | None:
        """Tải gói `.zip` từ `/export-xml` và giải nén an toàn. Trả `None` nếu HĐ không có XML (vd `ttxly === 6`)."""
        if int(row.get("ttxly") or 0) == 6:
            return None

        ep = str(row.get("ep") or ("sco-query" if row.get("form") == "pos" else "query"))
        params = urllib.parse.urlencode(
            {
                "nbmst": str(row.get("nbmst") or ""),
                "khhdon": str(row.get("khhdon") or ""),
                "shdon": str(row.get("shdon") or ""),
                "khmshdon": str(row.get("khmshdon") or ""),
            }
        )
        try:
            raw = self.request_raw(
                f"/{ep}/invoices/export-xml?{params}",
                action="Tải XML hóa đơn",
                expect_json=False,
                timeout_sec=60.0,
                retries=3,
                patient=patient,
                stop_event=stop_event,
            )
        except HddtApiError as err:
            if err.status in (400, 404, 422):
                return None
            raise

        if not isinstance(raw, (bytes, bytearray)) or not raw.startswith(b"PK"):
            return None
        extracted = safe_extract_invoice_zip(bytes(raw), assets_dir=self._assets_dir)
        extracted["zip_bytes"] = bytes(raw)
        return extracted

    def fetch_invoice_package(
        self,
        row: dict[str, Any],
        *,
        need_xml: bool = True,
        patient: bool = True,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Tải trọn gói 1 hóa đơn: ưu tiên `/export-xml` (ZIP), nếu không có hoặc `ttxly === 6` thì gọi `/detail`."""
        zip_data: dict[str, Any] | None = None
        if need_xml and int(row.get("ttxly") or 0) != 6:
            zip_data = self.fetch_invoice_zip(row, patient=patient, stop_event=stop_event)

        if zip_data and zip_data.get("xml_bytes"):
            return {
                "source": "xml",
                "xml_bytes": zip_data["xml_bytes"],
                "html_text": zip_data.get("html_text"),
                "files": zip_data.get("files") or {},
                "zip_bytes": zip_data.get("zip_bytes"),
                "cached_assets": zip_data.get("cached_assets") or [],
                "detail": None,
            }

        detail = self.fetch_invoice_detail(row, patient=patient, stop_event=stop_event)
        return {
            "source": "detail",
            "xml_bytes": None,
            "html_text": None,
            "files": {},
            "zip_bytes": None,
            "cached_assets": [],
            "detail": detail,
        }

    def fetch_original_invoice(
        self,
        nbmst: str,
        khmshdon: str,
        khhdon: str,
        shdon: str,
        *,
        ep: str = "query",
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any] | None:
        """Tải hóa đơn gốc nằm ngoài khoảng ngày tra cứu cho sheet `HĐ thay thế, điều chỉnh`."""
        try:
            detail = self.fetch_invoice_detail(
                {
                    "nbmst": nbmst,
                    "khmshdon": khmshdon,
                    "khhdon": khhdon,
                    "shdon": shdon,
                    "ep": ep,
                },
                patient=False,
                stop_event=stop_event,
            )
            return detail or None
        except HddtApiError as err:
            if err.code == "stopped":
                raise
            return None

    def check_illegal_bhp(
        self,
        msts: list[str],
        *,
        db: Any = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Kiểm tra doanh nghiệp rủi ro / hóa đơn bất hợp pháp công khai (có bộ nhớ đệm 24h trong SQLite)."""
        unique_msts = sorted({str(m or "").strip() for m in msts if str(m or "").strip()})
        if not unique_msts:
            return {"signature": "", "hits": {}, "fromCache": True}

        bhp_endpoint = "/nguoi-su-dung-hoa-don-bat-hop-phap"
        # Bước 1: Kiểm tra chữ ký phiên bản mới nhất trên cổng BHP công khai
        latest = self.request_raw(
            "/invoice/nbhdbhp/guest?sort=ncnhat:desc&size=1&search=",
            action="Kiểm tra danh sách BHP",
            endpoint=bhp_endpoint,
            auth=False,
            expect_json=True,
            timeout_sec=25.0,
            retries=2,
            stop_event=stop_event,
        )
        datas = (latest or {}).get("datas") or []
        top = datas[0] if datas else {}
        sig = f"{(latest or {}).get('total', 0)}|{top.get('ncnhat', '')}|{top.get('id', '')}"

        cache_key = "bhp:" + ",".join(unique_msts)
        now_ms = int(time.time() * 1000)
        if db is not None:
            cached = db.get_bhp_cache(cache_key)
            if (
                cached
                and cached.get("signature") == sig
                and (now_ms - int(cached.get("checkedAt") or 0)) < BHP_FRESH_MS
            ):
                return {
                    "signature": sig,
                    "hits": cached.get("payload", {}).get("hits", {}),
                    "fromCache": True,
                }

        hits: dict[str, dict[str, Any]] = {}
        # Bước 2: Tra cứu theo lô 40 MST / lượt
        for start in range(0, len(unique_msts), BHP_BATCH_SIZE):
            batch = unique_msts[start : start + BHP_BATCH_SIZE]
            expr = f"mst=in=({','.join(batch)})"
            qs = urllib.parse.urlencode({"size": str(PAGE_SIZE), "search": expr}, safe="=(),")
            res = self.request_raw(
                f"/invoice/nbhdbhp/guest?{qs}",
                action="Tra cứu doanh nghiệp BHP",
                endpoint=bhp_endpoint,
                auth=False,
                expect_json=True,
                timeout_sec=30.0,
                retries=2,
                stop_event=stop_event,
            )
            for item in (res or {}).get("datas") or []:
                mst = str(item.get("mst") or "").strip()
                item_id = str(item.get("id") or "").strip()
                if not mst:
                    continue
                listed_invoices: list[dict[str, Any]] = []
                if item_id:
                    for prefix in ("/invoice/hdbhp/guest/findByNNT", "/mtt-invoice/hdbhp/guest/findByNNT"):
                        try:
                            inv_res = self.request_raw(
                                f"{prefix}/{item_id}/{urllib.parse.quote(mst)}?byNmua=false",
                                action="Chi tiết hóa đơn BHP",
                                endpoint=bhp_endpoint,
                                auth=False,
                                expect_json=True,
                                timeout_sec=25.0,
                                retries=1,
                                stop_event=stop_event,
                            )
                            if isinstance(inv_res, list):
                                listed_invoices.extend([x for x in inv_res if isinstance(x, dict)])
                            elif isinstance(inv_res, dict) and isinstance(inv_res.get("datas"), list):
                                listed_invoices.extend([x for x in inv_res["datas"] if isinstance(x, dict)])
                        except HddtApiError as err:
                            if err.code == "stopped":
                                raise
                hits[mst] = {
                    "mst": mst,
                    "id": item_id,
                    "ten": str(item.get("tennnt") or item.get("ten") or ""),
                    "ncnhat": str(item.get("ncnhat") or ""),
                    "invoices": listed_invoices,
                }

        if db is not None:
            db.save_bhp_cache(
                cache_key,
                signature=sig,
                payload={"hits": hits},
                checked_at=now_ms,
            )

        return {"signature": sig, "hits": hits, "fromCache": False}
