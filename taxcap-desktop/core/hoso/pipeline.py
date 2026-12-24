"""Pipeline nghiệp vụ tải Hồ sơ thuế (DVC & Thuế điện tử) cho TaxCap Desktop.

Đáp ứng chuẩn cấu trúc thư mục và quy tắc nghiệp vụ gốc (`hoso-content.js` & `panel-hoso.js`):
- Đường dẫn lưu tệp:
  `<outputDir>/HoSoThue/<TenCongTy>/<ThueDienTu|DVC>/<maGiaoDich>_<HoSo|ThongBao>[_n].<ext>`
- Bảo toàn 100% quy trình cổng DVC/TĐT:
  1. Kiểm tra bản quyền & giới hạn MST (`check_mst_allowed(..., feature="hoso")`).
  2. Tra cứu phân trang (`size=100`, lọc mốc 01/07/2025, tối đa 12 tháng).
  3. Lọc trạng thái `Được chấp nhận` (bỏ qua "không chấp nhận" / "từ chối" nếu bật `acceptedOnly`).
  4. Sắp xếp hồ sơ theo số trang tăng dần, gọi `goto_page(row.page)` trước `fetch_detail(row)`.
  5. Tải tuần tự từng file `hoso` (`validateIdTkhai` -> `downloadhoso[-tdt]`) và `thongbao`
     (`downloadthongbao[-tdt]`), kiểm tra nghiêm ngặt confinement đường dẫn trước khi ghi đĩa.
  6. Ngắt tức thì qua `stop_event` và vẫn bảo toàn toàn bộ file đã tải.
  7. Ghi nhận lượt sử dụng `license.record_usage("hoso", 1)` khi tải được ít nhất 1 file.
- TUYỆT ĐỐI KHÔNG xuất file Excel tổng hợp cho phân hệ `HoSoThue` (đúng giới hạn phạm vi).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from core.hoso.client import GdtHosoClient, HosoApiError, _interruptible_sleep
from core.hoso.parser import (
    DOWNLOAD_ROOT,
    KIND_NONE,
    build_hoso_filename,
    folder_of,
    is_rejected_status,
    safe_hoso_name,
    validate_hoso_date_range,
)
from core.license.manager import normalize_mst
from core.storage.database import TaxCapDatabase

_LICENSE_STOP_CODES = frozenset(
    {"MST_LIMIT", "LOCKED", "EXPIRED", "DEVICE_LIMIT", "DAILY_LIMIT", "UNACTIVATED"}
)


def _safe_write_confined(base_dir: Path, filename: str, data: bytes) -> Path:
    """Ghi tệp an toàn với kiểm tra confinement tuyệt đối bên trong `base_dir`."""
    base_dir.mkdir(parents=True, exist_ok=True)
    resolved_base = base_dir.resolve()
    dest = (resolved_base / filename).resolve()
    if not dest.is_relative_to(resolved_base):
        raise HosoApiError(f"Từ chối ghi tệp ra ngoài thư mục lưu trữ: {filename}", code="path_traversal")
    dest.write_bytes(data)
    return dest


class HosoCompanyPipeline:
    """Bộ chạy nghiệp vụ Hồ sơ thuế cho cả chế độ tra cứu lẻ và hàng đợi Multi-MST."""

    def __init__(
        self,
        db: TaxCapDatabase,
        *,
        auth_manager: Any = None,
        license_manager: Any = None,
        emit_event: Callable[[str, dict[str, Any]], None] | None = None,
        client_factory: Callable[..., GdtHosoClient] | None = None,
    ) -> None:
        self.db = db
        self.auth = auth_manager
        self.license = license_manager
        self._emit = emit_event or (lambda _evt, _payload: None)
        self._client_factory = client_factory

        # Lưu ngữ cảnh tra cứu gần nhất trong RAM để nút "Tải lẻ / Tải tất cả" khôi phục được trang
        self._lock = threading.RLock()
        self._last_searches: dict[tuple[str, str], dict[str, Any]] = {}

    def _get_live_session_bundle(
        self,
        mst: str,
        source: str,
        fallback_session: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], str, str]:
        """Lấy Cookie & CSRF thuần RAM từ `AuthManager.sessions` (cả DVC và TĐT dùng chung cổng DVC)."""
        cookies: dict[str, str] = {}
        csrf_token = ""
        csrf_header = "X-XSRF-TOKEN"

        if self.auth is not None and hasattr(self.auth, "sessions"):
            preferred = "tdt" if source == "tdt" else "dvc"
            alternate = "dvc" if preferred == "tdt" else "tdt"
            for portal_key in (preferred, alternate):
                live = self.auth.sessions.get_session(mst, portal_key)
                if live is not None and live.is_usable():
                    cookies = dict(getattr(live, "cookies", {}) or {})
                    csrf_token = str(getattr(live, "csrf_token", "") or "")
                    csrf_header = str(getattr(live, "csrf_header", "") or "X-XSRF-TOKEN")
                    break

        if not cookies and fallback_session:
            raw_cookies = fallback_session.get("cookies")
            if isinstance(raw_cookies, dict):
                cookies = dict(raw_cookies)
            csrf_token = csrf_token or str(fallback_session.get("csrfToken") or "")
            csrf_header = str(fallback_session.get("csrfHeader") or csrf_header)

        return cookies, csrf_token, csrf_header

    def _make_client(
        self,
        *,
        cookies: dict[str, str],
        csrf_token: str = "",
        csrf_header: str = "X-XSRF-TOKEN",
    ) -> GdtHosoClient:
        settings = self.db.get_settings()
        custom_onnx = str(settings.get("onnxModelPath") or "")
        onnx_solver = getattr(self.auth, "onnx_solver", None) if self.auth is not None else None
        if self._client_factory is not None:
            return self._client_factory(
                cookies=cookies,
                csrf_token=csrf_token,
                csrf_header=csrf_header,
                onnx_solver=onnx_solver,
                custom_onnx_path=custom_onnx,
            )
        return GdtHosoClient(
            cookies=cookies,
            csrf_token=csrf_token,
            csrf_header=csrf_header,
            onnx_solver=onnx_solver,
            custom_onnx_path=custom_onnx,
            on_log=lambda msg: self._emit("hoso_log", {"message": msg}),
        )

    def _check_mst_license(self, raw_mst: str) -> tuple[bool, str, str]:
        if not raw_mst or self.license is None or not hasattr(self.license, "check_mst_allowed"):
            return True, "", ""
        res = self.license.check_mst_allowed(raw_mst, feature="hoso")
        if res.get("ok"):
            return True, "", ""
        code = str(res.get("reason") or "MST_LIMIT")
        msg = str(res.get("message") or "Mã số thuế này vượt quá giới hạn MST của mã kích hoạt.")
        return False, code, msg

    def search_for_company(
        self,
        company: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
        *,
        session: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Tra cứu danh sách hồ sơ thuế cho 1 MST trên nguồn DVC hoặc TĐT."""
        mst = normalize_mst(str(company.get("mst") or ""))
        source = str(options.get("source") or "dvc").strip().lower()
        from_date = str(options.get("fromDate") or options.get("tuNgay") or "").strip()
        to_date = str(options.get("toDate") or options.get("denNgay") or "").strip()
        ma_to_khai = str(options.get("maToKhai") or "").strip()
        if ma_to_khai.upper() == "ALL":
            ma_to_khai = ""
        captcha = str(options.get("captcha") or "").strip()

        ok_range, range_err = validate_hoso_date_range(source, from_date, to_date)
        if not ok_range:
            return {"ok": False, "code": "invalid_date_range", "message": range_err}

        ok_lic, lic_code, lic_msg = self._check_mst_license(mst)
        if not ok_lic:
            return {"ok": False, "code": lic_code, "message": lic_msg}

        cookies, csrf_token, csrf_header = self._get_live_session_bundle(mst, source, session)
        if not cookies:
            return {
                "ok": False,
                "code": "missing_dvc_session",
                "requiresWebview": True,
                "message": "Chưa có phiên Cookie DVC hợp lệ trên RAM — hãy đăng nhập Lớp 1/2/3 cho công ty này.",
            }

        client = self._make_client(
            cookies=cookies,
            csrf_token=csrf_token,
            csrf_header=csrf_header,
        )

        self._emit(
            "hoso_progress",
            {
                "mst": mst,
                "source": source,
                "stage": "searching",
                "message": f"Đang tra cứu hồ sơ {source.upper()} cho MST {mst}...",
            },
        )

        try:
            res = client.search(
                source=source,
                tu_ngay=from_date,
                den_ngay=to_date,
                ma_to_khai=ma_to_khai,
                captcha=captcha,
                stop_event=stop_event,
                on_progress=lambda p: self._emit(
                    "hoso_progress",
                    {
                        "mst": mst,
                        "source": source,
                        "stage": "searching",
                        "page": p["page"],
                        "pages": p["pages"],
                        "count": p["count"],
                        "total": p["total"],
                        "message": f"Đọc trang {p['page']}/{p['pages']} ({p['count']}/{p['total']} hồ sơ)",
                    },
                ),
            )
        except HosoApiError as err:
            return {
                "ok": False,
                "code": err.code,
                "requiresWebview": err.code in ("session_expired", "captcha_invalid"),
                "message": str(err),
            }

        rows = res.get("rows") or []
        meta = res.get("meta") or {}
        stopped = bool(res.get("stopped"))

        # Chuẩn hóa cấu trúc trường cho đồng bộ UI + SQLite
        normalized_rows: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["id"] = str(r.get("maHoSo") or r.get("maGiaoDich") or "")
            item["tenToKhai"] = str(r.get("toKhai") or r.get("tenTTHC") or "")
            item["kyKeKhai"] = str(r.get("kyTinhThue") or "")
            item["maToKhai"] = str(r.get("maToKhai") or ma_to_khai or "")
            item["soThongBao"] = str(r.get("soThongBao") or "")
            item["hasThongBao"] = True
            normalized_rows.append(item)

        if normalized_rows:
            self.db.upsert_hoso_rows(mst, normalized_rows)

        with self._lock:
            self._last_searches[(mst, source)] = {
                "source": source,
                "tuNgay": from_date,
                "denNgay": to_date,
                "maToKhai": ma_to_khai,
                "captcha": captcha,
                "rows": normalized_rows,
                "companyName": meta.get("company") or company.get("name") or mst,
            }

        return {
            "ok": True,
            "mst": mst,
            "source": source,
            "rows": normalized_rows,
            "total": int(res.get("total") or len(normalized_rows)),
            "stopped": stopped,
            "companyName": meta.get("company") or company.get("name") or mst,
            "toKhai": meta.get("toKhai") or [],
            "message": (
                f"Đã dừng — tìm thấy {len(normalized_rows)} hồ sơ."
                if stopped
                else f"Tìm thấy {len(normalized_rows)} hồ sơ ({source.upper()})."
            ),
        }

    def download_rows_for_company(
        self,
        company: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
        *,
        session: dict[str, Any] | None = None,
        client: GdtHosoClient | None = None,
        prefetched_rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Tải tuần tự các hồ sơ thuế (Tờ khai + Thông báo) theo thứ tự trang tăng dần."""
        mst = normalize_mst(str(company.get("mst") or ""))
        source = str(options.get("source") or "dvc").strip().lower()
        raw_kinds = options.get("kinds")
        if isinstance(raw_kinds, list):
            kinds = [k for k in ("hoso", "thongbao") if k in raw_kinds]
        else:
            kinds = []
            if options.get("dlHoso", True):
                kinds.append("hoso")
            if options.get("dlThongBao", True):
                kinds.append("thongbao")
        if not kinds:
            return {"ok": False, "code": "empty_kinds", "message": "Hãy chọn ít nhất 1 loại tệp cần tải (Hồ sơ / Thông báo)."}

        accepted_only = bool(options.get("acceptedOnly", True))
        requested_ids = options.get("ids")
        id_filter = {str(x) for x in requested_ids} if isinstance(requested_ids, list) and requested_ids else None

        ok_lic, lic_code, lic_msg = self._check_mst_license(mst)
        if not ok_lic:
            return {"ok": False, "code": lic_code, "message": lic_msg}

        with self._lock:
            saved_ctx = self._last_searches.get((mst, source))

        source_rows = list(prefetched_rows or options.get("rows") or (saved_ctx or {}).get("rows") or [])
        if not source_rows:
            return {
                "ok": True,
                "processedCount": 0,
                "downloadedFiles": 0,
                "errorCount": 0,
                "outputDir": "",
                "message": "Không có hồ sơ nào để tải trong kỳ đã chọn.",
            }

        # Lọc theo IDs (nếu tải lẻ/chọn) và bộ lọc Trạng thái "Được chấp nhận"
        rows_to_dl: list[dict[str, Any]] = []
        for r in source_rows:
            row_id = str(r.get("maHoSo") or r.get("id") or "")
            if id_filter is not None and row_id not in id_filter:
                continue
            if id_filter is None and accepted_only and is_rejected_status(str(r.get("trangThai") or "")):
                continue
            rows_to_dl.append(r)

        # Sắp xếp tăng dần theo trang kết quả — máy chủ GDT chỉ mở chi tiết cho hồ sơ trên trang hiện tại
        rows_to_dl.sort(key=lambda r: int(r.get("page") or 1))

        if not rows_to_dl:
            return {
                "ok": True,
                "processedCount": 0,
                "downloadedFiles": 0,
                "errorCount": 0,
                "outputDir": "",
                "message": "Không có hồ sơ nào ở trạng thái Được chấp nhận để tải.",
            }

        if client is None:
            cookies, csrf_token, csrf_header = self._get_live_session_bundle(mst, source, session)
            if not cookies:
                return {
                    "ok": False,
                    "code": "missing_dvc_session",
                    "requiresWebview": True,
                    "message": "Chưa có phiên Cookie DVC hợp lệ trên RAM.",
                }
            client = self._make_client(
                cookies=cookies,
                csrf_token=csrf_token,
                csrf_header=csrf_header,
            )

        # Khôi phục ngữ cảnh truy vấn nếu client chưa có (vd. tải lại sau khi chuyển màn hình)
        if client._query_src is None:
            from_date = str(options.get("fromDate") or (saved_ctx or {}).get("tuNgay") or "")
            to_date = str(options.get("toDate") or (saved_ctx or {}).get("denNgay") or "")
            ma_to_khai = str(options.get("maToKhai") or (saved_ctx or {}).get("maToKhai") or "")
            if ma_to_khai.upper() == "ALL":
                ma_to_khai = ""
            captcha = str(options.get("captcha") or (saved_ctx or {}).get("captcha") or "")
            if from_date and to_date:
                client.restore_query(
                    source=source,
                    tu_ngay=from_date,
                    den_ngay=to_date,
                    ma_to_khai=ma_to_khai,
                    captcha=captcha,
                )

        # Cấu trúc thư mục chuẩn: <outputDir>/HoSoThue/<TenCongTy>/<ThueDienTu|DVC>/
        settings = self.db.get_settings()
        root_out = Path(str(options.get("outputDir") or settings.get("outputDir") or ".")).expanduser()
        portal_company_name = str((saved_ctx or {}).get("companyName") or company.get("name") or mst)
        company_dir = safe_hoso_name(portal_company_name, fallback="CongTy", max_len=120)
        target_dir = root_out / DOWNLOAD_ROOT / company_dir / folder_of(source)
        target_dir.mkdir(parents=True, exist_ok=True)

        verified_mst = mst
        synced = False
        done_rows = 0
        downloaded_files = 0
        error_count = 0
        saved_paths: list[str] = []
        row_results: list[dict[str, Any]] = []
        updated_cache_rows: list[dict[str, Any]] = []

        for row in rows_to_dl:
            if stop_event.is_set():
                self._emit(
                    "hoso_progress",
                    {
                        "mst": mst,
                        "source": source,
                        "done": done_rows,
                        "total": len(rows_to_dl),
                        "downloadedFiles": downloaded_files,
                        "message": f"Đã dừng an toàn — đã lưu {downloaded_files} tệp vào {target_dir}.",
                    },
                )
                break

            row_id = str(row.get("maHoSo") or row.get("id") or "")
            ma_gd = str(row.get("maGiaoDich") or row_id)
            row_page = int(row.get("page") or 1)
            row_status_entry: dict[str, Any] = {"id": row_id, "maGiaoDich": ma_gd, "kinds": {}}

            for k in kinds:
                self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": k, "state": "loading", "text": "Đang tải…"})

            try:
                if not client.goto_page(row_page, force=not synced):
                    raise HosoApiError(f"Không chuyển được tới trang kết quả {row_page}", code="goto_page_failed")
                synced = True

                det = client.fetch_detail(row)
                det_mst = normalize_mst(str(det.get("mst") or ""))
                if det_mst and det_mst != verified_mst:
                    ok_det_lic, det_code, det_msg = self._check_mst_license(det_mst)
                    if not ok_det_lic:
                        raise HosoApiError(det_msg, code=det_code)
                    verified_mst = det_mst

                det_files = det.get("files") or []
                saved_by_kind: dict[str, list[str]] = {"hoso": [], "thongbao": []}

                for kind in kinds:
                    if stop_event.is_set():
                        self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": kind, "state": "warn", "text": "Đã dừng"})
                        row_status_entry["kinds"][kind] = {"state": "warn", "text": "Đã dừng"}
                        continue

                    matched_files = [f for f in det_files if f.get("kind") == kind]
                    if not matched_files:
                        none_txt = KIND_NONE.get(kind, "Không có tệp")
                        self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": kind, "state": "warn", "text": none_txt})
                        row_status_entry["kinds"][kind] = {"state": "warn", "text": none_txt}
                        continue

                    try:
                        kind_count = 0
                        for idx, file_spec in enumerate(matched_files):
                            if stop_event.is_set():
                                break
                            dl = client.download_file(file_spec)
                            fname = build_hoso_filename(
                                ma_gd,
                                kind,
                                dl.get("fileName", ""),
                                index=idx,
                                total_files=len(matched_files),
                            )
                            written = _safe_write_confined(target_dir, fname, dl["bytes"])
                            saved_paths.append(str(written))
                            saved_by_kind[kind].append(str(written))
                            kind_count += 1
                            downloaded_files += 1
                            if _interruptible_sleep(client.file_delay_s, stop_event):
                                break

                        state = "ok" if kind_count > 0 else "warn"
                        txt = f"{kind_count} file" if kind_count > 0 else "Đã dừng"
                        self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": kind, "state": state, "text": txt})
                        row_status_entry["kinds"][kind] = {"state": state, "text": txt}
                    except HosoApiError as err:
                        error_count += 1
                        self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": kind, "state": "error", "text": str(err)})
                        row_status_entry["kinds"][kind] = {"state": "error", "text": str(err)}
                        self._emit("hoso_log", {"level": "error", "message": f"{ma_gd} ({kind}): {err}"})

                cache_row = dict(row)
                cache_row["hosoFiles"] = saved_by_kind["hoso"]
                cache_row["thongbaoFiles"] = saved_by_kind["thongbao"]
                updated_cache_rows.append(cache_row)

            except HosoApiError as err:
                error_count += 1
                for k in kinds:
                    self._emit("hoso_row_status", {"mst": mst, "id": row_id, "kind": k, "state": "error", "text": str(err)})
                    row_status_entry["kinds"][k] = {"state": "error", "text": str(err)}
                self._emit("hoso_log", {"level": "error", "message": f"{ma_gd}: {err}"})
                if err.code in _LICENSE_STOP_CODES:
                    if updated_cache_rows:
                        self.db.upsert_hoso_rows(mst, updated_cache_rows)
                    return {
                        "ok": False,
                        "code": err.code,
                        "processedCount": done_rows,
                        "downloadedFiles": downloaded_files,
                        "outputDir": str(target_dir),
                        "message": str(err),
                    }

            row_results.append(row_status_entry)
            done_rows += 1
            self._emit(
                "hoso_progress",
                {
                    "mst": mst,
                    "source": source,
                    "done": done_rows,
                    "total": len(rows_to_dl),
                    "downloadedFiles": downloaded_files,
                    "message": f"Đã xử lý {done_rows}/{len(rows_to_dl)} hồ sơ ({downloaded_files} tệp)",
                },
            )
            if _interruptible_sleep(client.row_delay_s, stop_event):
                break

        if updated_cache_rows:
            self.db.upsert_hoso_rows(mst, updated_cache_rows)

        if downloaded_files > 0 and self.license is not None and hasattr(self.license, "record_usage"):
            try:
                self.license.record_usage("hoso", 1)
            except Exception:
                pass

        stopped_now = stop_event.is_set()
        summary_msg = (
            f"Đã dừng an toàn ({done_rows}/{len(rows_to_dl)} hồ sơ, {downloaded_files} tệp)."
            if stopped_now
            else f"Hoàn tất {done_rows} hồ sơ · {downloaded_files} tệp ({folder_of(source)})"
            + (f" · {error_count} lỗi" if error_count else "")
        )
        return {
            "ok": not stopped_now or downloaded_files > 0,
            "code": "stopped" if stopped_now else "ok",
            "stopped": stopped_now,
            "processedCount": done_rows,
            "downloadedFiles": downloaded_files,
            "errorCount": error_count,
            "outputDir": str(target_dir),
            "savedPaths": saved_paths,
            "rowResults": row_results,
            "message": summary_msg,
        }

    def run_for_company(
        self,
        company: dict[str, Any],
        session: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
    ) -> dict[str, Any]:
        """Điểm vào trọn gói cho `MultiMstQueueRunner` khi chạy lô nhiều MST cho cổng DVC/TĐT."""
        mst = normalize_mst(str(company.get("mst") or ""))
        source = str(options.get("source") or session.get("portal") or "dvc").strip().lower()
        if source not in ("dvc", "tdt"):
            source = "dvc"

        cookies, csrf_token, csrf_header = self._get_live_session_bundle(mst, source, session)
        if not cookies:
            return {
                "ok": False,
                "code": "missing_dvc_session",
                "requiresWebview": True,
                "message": "Chưa có phiên Cookie DVC/TĐT hợp lệ cho công ty này.",
            }

        client = self._make_client(
            cookies=cookies,
            csrf_token=csrf_token,
            csrf_header=csrf_header,
        )

        # Bước 1: Tra cứu danh sách hồ sơ trong khoảng ngày
        from_date = str(options.get("fromDate") or ("2025-07-01" if source == "dvc" else "2025-01-01"))
        to_date = str(options.get("toDate") or ("2025-12-31" if source == "dvc" else "2025-06-30"))
        ma_to_khai = str(options.get("maToKhai") or "")
        if ma_to_khai.upper() == "ALL":
            ma_to_khai = ""
        captcha = str(options.get("captcha") or "")

        ok_range, range_err = validate_hoso_date_range(source, from_date, to_date)
        if not ok_range:
            return {"ok": False, "code": "invalid_date_range", "message": range_err}

        ok_lic, lic_code, lic_msg = self._check_mst_license(mst)
        if not ok_lic:
            return {"ok": False, "code": lic_code, "message": lic_msg}

        try:
            search_res = client.search(
                source=source,
                tu_ngay=from_date,
                den_ngay=to_date,
                ma_to_khai=ma_to_khai,
                captcha=captcha,
                stop_event=stop_event,
            )
        except HosoApiError as err:
            return {
                "ok": False,
                "code": err.code,
                "requiresWebview": err.code in ("session_expired", "captcha_invalid"),
                "message": str(err),
            }

        rows = search_res.get("rows") or []
        meta = search_res.get("meta") or {}
        if rows:
            self.db.upsert_hoso_rows(mst, rows)

        with self._lock:
            self._last_searches[(mst, source)] = {
                "source": source,
                "tuNgay": from_date,
                "denNgay": to_date,
                "maToKhai": ma_to_khai,
                "captcha": captcha,
                "rows": rows,
                "companyName": meta.get("company") or company.get("name") or mst,
            }

        if stop_event.is_set():
            return {
                "ok": False,
                "code": "stopped",
                "processedCount": 0,
                "message": "Đã dừng theo yêu cầu sau khi tra cứu.",
            }

        # Bước 2: Tải tuần tự các hồ sơ phù hợp (dùng ngay cùng `client` đã giữ trạng thái trang)
        dl_res = self.download_rows_for_company(
            company,
            {**options, "source": source, "fromDate": from_date, "toDate": to_date, "maToKhai": ma_to_khai},
            stop_event,
            session=session,
            client=client,
            prefetched_rows=rows,
        )
        if not dl_res.get("ok"):
            return dl_res

        return {
            "ok": True,
            "processedCount": int(dl_res.get("downloadedFiles") or 0),
            "message": str(dl_res.get("message") or "Hoàn tất tải Hồ sơ thuế."),
            "extra": {
                "outputDir": str(dl_res.get("outputDir") or ""),
                "downloadedFiles": int(dl_res.get("downloadedFiles") or 0),
                "processedRows": int(dl_res.get("processedCount") or 0),
                "totalFound": len(rows),
                "errorCount": int(dl_res.get("errorCount") or 0),
                "source": source,
            },
        }
