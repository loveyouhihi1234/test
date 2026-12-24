"""Cầu nối JavaScript <-> Python cho PyWebView (`pywebview.api`).

Thiết kế bất đồng bộ chuẩn Desktop:
- Mọi lời gọi từ giao diện React (`window.pywebview.api.*`) đều trả JSON tuần tự hóa sạch sẽ.
- Tích hợp đầy đủ Chặng 2 (Bản quyền HWID, SQLite WAL, DPAPI) + Chặng 3 (Giải Captcha SVG/ONNX cục bộ,
  Xác thực 3 lớp thuần RAM, Hàng đợi Multi-MST chịu lỗi từng công ty và dừng tức thì qua `threading.Event`).
- Đẩy sự kiện tiến độ ngược về React qua `window.dispatchEvent(new CustomEvent('taxcap:event', ...))`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from core.auth.auth_manager import AuthManager
from core.config import APP_NAME, APP_VERSION, get_assets_dir, get_bundled_assets_dir
from core.hddt.pipeline import HddtCompanyPipeline
from core.hoso.pipeline import HosoCompanyPipeline
from core.license.manager import LicenseManager, normalize_mst
from core.queue.multi_mst import MultiMstQueueRunner
from core.storage.database import TaxCapDatabase


class TaxCapDesktopApi:
    """Lớp API phơi bày trực tiếp sang `window.pywebview.api` của PyWebView."""

    def __init__(
        self,
        db: TaxCapDatabase | None = None,
        license_manager: LicenseManager | None = None,
        auth_manager: AuthManager | None = None,
        queue_runner: MultiMstQueueRunner | None = None,
        hddt_pipeline: HddtCompanyPipeline | None = None,
        hoso_pipeline: HosoCompanyPipeline | None = None,
    ) -> None:
        self.db = db or TaxCapDatabase()
        self.license = license_manager or LicenseManager(self.db)
        self.auth = auth_manager or AuthManager(self.db)
        self._window: Any = None
        self._stop_event = threading.Event()
        self.hddt_pipeline = hddt_pipeline or HddtCompanyPipeline(
            self.db,
            auth_manager=self.auth,
            license_manager=self.license,
            emit_event=self.emit_event,
        )
        if self.hddt_pipeline.auth is None:
            self.hddt_pipeline.auth = self.auth
        self.hoso_pipeline = hoso_pipeline or HosoCompanyPipeline(
            self.db,
            auth_manager=self.auth,
            license_manager=self.license,
            emit_event=self.emit_event,
        )
        if self.hoso_pipeline.auth is None:
            self.hoso_pipeline.auth = self.auth
        self.queue = queue_runner or MultiMstQueueRunner(
            self.db,
            self.auth,
            emit_event=self.emit_event,
            company_task_handler=self._dispatch_company_task,
        )

    def _dispatch_company_task(
        self,
        company: dict[str, Any],
        session: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
    ) -> dict[str, Any]:
        """Điều phối công việc từng công ty: HĐĐT chạy Pipeline Chặng 4; DVC/TĐT chạy Pipeline Chặng 5."""
        portal = str(session.get("portal") or "hddt").lower()
        if portal == "hddt":
            return self.hddt_pipeline.run_for_company(company, session, options, stop_event)
        if portal in ("dvc", "tdt"):
            return self.hoso_pipeline.run_for_company(company, session, options, stop_event)
        return self.queue._default_stage3_handler(company, session, options, stop_event)

    def attach_window(self, window: Any) -> None:
        """Gắn đối tượng cửa sổ PyWebView sau khi khởi tạo để mở hộp thoại chọn thư mục/tệp & đẩy sự kiện."""
        self._window = window

    def emit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """Đẩy sự kiện tiến độ/phiên thời gian thực từ luồng nền Python về React UI."""
        if self._window is None:
            return
        data = json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False)
        js = f"window.dispatchEvent(new CustomEvent('taxcap:event', {{ detail: {data} }}));"
        try:
            self._window.evaluate_js(js)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Trạng thái khởi động, Bản quyền & HWID
    # ------------------------------------------------------------------

    def get_bootstrap_state(self) -> dict[str, Any]:
        """Trả toàn bộ trạng thái ban đầu cho React trong 1 lần gọi duy nhất."""
        lic_status = self.license.get_status()
        settings = self.get_settings()
        companies = self.db.list_companies()
        return {
            "ok": True,
            "appName": APP_NAME,
            "appVersion": APP_VERSION,
            "dpapiBackend": self.db.cipher.backend_name,
            "licenseStatus": lic_status,
            "settings": settings,
            "companies": companies,
            "assets": self.get_asset_status(),
            "sessionStatuses": self.auth.get_session_statuses(),
            "captchaSolver": self.auth.get_solver_status(),
        }

    def get_license_status(self) -> dict[str, Any]:
        return self.license.get_status()

    def activate_license(self, license_key: str, license_api_url: str = "") -> dict[str, Any]:
        return self.license.refresh_if_needed(
            force=True,
            license_key=license_key,
            license_api_url=license_api_url,
        )

    def refresh_license(self) -> dict[str, Any]:
        return self.license.refresh_if_needed(force=True)

    def deactivate_license(self) -> dict[str, Any]:
        return self.license.deactivate()

    def get_hwid_debug_info(self) -> dict[str, Any]:
        """Trả chi tiết từng thành phần HWID để hiển thị trong Cài đặt & đối chiếu với Extension."""
        dev = self.license.get_device_info()
        return {
            "ok": True,
            "deviceId": dev["deviceId"],
            "deviceLabel": dev["deviceLabel"],
            "profile": dev["profile"],
        }

    # ------------------------------------------------------------------
    # Kho công ty Multi-MST
    # ------------------------------------------------------------------

    def list_companies(self) -> dict[str, Any]:
        return {"ok": True, "companies": self.db.list_companies()}

    def save_company(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            saved = self.db.upsert_company(payload or {})
            return {"ok": True, "company": saved, "companies": self.db.list_companies()}
        except ValueError as err:
            return {"ok": False, "message": str(err)}
        except Exception as err:
            return {"ok": False, "message": f"Không lưu được thông tin công ty: {err}"}

    def delete_company(self, mst: str) -> dict[str, Any]:
        self.auth.clear_session(mst)
        deleted = self.db.delete_company(mst)
        return {
            "ok": deleted,
            "companies": self.db.list_companies(),
            "sessionStatuses": self.auth.get_session_statuses(),
        }

    # ------------------------------------------------------------------
    # Bộ giải Captcha & Xác thực 3 lớp (Chặng 3)
    # ------------------------------------------------------------------

    def get_captcha_solver_status(self) -> dict[str, Any]:
        return self.auth.get_solver_status()

    def get_session_statuses(self) -> dict[str, Any]:
        return {"ok": True, "sessionStatuses": self.auth.get_session_statuses()}

    def test_company_login(
        self,
        mst: str,
        portal: str = "hddt",
        force_relogin: bool = True,
    ) -> dict[str, Any]:
        """Kiểm tra đăng nhập Lớp 1 (API + giải Captcha SVG/ONNX cục bộ) cho 1 công ty."""
        return self.auth.ensure_authenticated(
            mst,
            portal=portal,
            force_relogin=bool(force_relogin),
            stop_event=self._stop_event,
        )

    def open_webview_login(self, mst: str, portal: str = "hddt") -> dict[str, Any]:
        """Mở cửa sổ Edge WebView2 độc lập từng MST (Lớp 2) cho VNeID / OTP / WAF."""
        return self.auth.open_webview_login(mst, portal=portal, on_event=self.emit_event)

    def set_manual_session(
        self,
        mst: str,
        hddt_jwt: str = "",
        dvc_cookie: str = "",
    ) -> dict[str, Any]:
        """Nạp phiên tạm Lớp 3 (JWT HDDT / Cookie DVC) thuần RAM — không ghi đĩa hay log."""
        return self.auth.set_manual_session(mst, hddt_jwt=hddt_jwt, dvc_cookie=dvc_cookie)

    def clear_manual_session(self, mst: str, portal: str = "") -> dict[str, Any]:
        """Xóa phiên đang lưu trên RAM cho 1 công ty (hoặc 1 cổng cụ thể)."""
        return self.auth.clear_session(mst, portal=portal)

    # ------------------------------------------------------------------
    # Hàng đợi Multi-MST chạy nền chịu lỗi (Chặng 3)
    # ------------------------------------------------------------------

    def start_multi_mst_batch(
        self,
        mst_list: list[str],
        portal: str = "hddt",
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Khởi chạy hàng đợi Multi-MST trên Background Worker Thread."""
        self._stop_event.clear()
        return self.queue.start_async(mst_list or [], portal=portal, options=options or {})

    def get_batch_status(self) -> dict[str, Any]:
        """Trả trạng thái hiện tại của hàng đợi Multi-MST."""
        return self.queue.get_snapshot()

    # ------------------------------------------------------------------
    # Hóa đơn & Hồ sơ thuế đã lưu trong SQLite / Thao tác trực tiếp DVC/TĐT (Chặng 5)
    # ------------------------------------------------------------------

    def list_cached_invoices(self, mst_cty: str = "", kind: str = "") -> dict[str, Any]:
        rows = self.db.list_invoices(mst_cty=mst_cty, kind=kind)
        return {"ok": True, "invoices": rows}

    def list_cached_hoso(self, mst_cty: str = "", source: str = "") -> dict[str, Any]:
        rows = self.db.list_hoso_rows(mst_cty=mst_cty, source=source)
        return {"ok": True, "rows": rows}

    def search_hoso(self, mst: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        """Tra cứu danh sách hồ sơ thuế (DVC / Thuế điện tử) cho 1 công ty."""
        norm_mst = normalize_mst(mst)
        if not norm_mst:
            return {"ok": False, "code": "invalid_mst", "message": "Mã số thuế không hợp lệ."}
        opts = dict(options or {})
        source = str(opts.get("source") or "dvc").strip().lower()
        if source not in ("dvc", "tdt"):
            source = "dvc"

        companies = {c["mst"]: c for c in self.db.list_companies()}
        company = companies.get(norm_mst)
        if not company:
            return {"ok": False, "code": "company_not_found", "message": f"Không tìm thấy công ty MST {norm_mst}."}

        self._stop_event.clear()
        auth_res = self.auth.ensure_authenticated(
            norm_mst,
            portal=source,
            force_relogin=False,
            stop_event=self._stop_event,
        )
        if not auth_res.get("ok"):
            return auth_res

        res = self.hoso_pipeline.search_for_company(
            company,
            {**opts, "source": source},
            self._stop_event,
            session=auth_res.get("session"),
        )
        res["sessionStatuses"] = self.auth.get_session_statuses()
        return res

    def download_hoso_rows(self, mst: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        """Tải lẻ hoặc tải tất cả hồ sơ thuế đang hiển thị cho 1 công ty (KHÔNG xuất Excel)."""
        norm_mst = normalize_mst(mst)
        if not norm_mst:
            return {"ok": False, "code": "invalid_mst", "message": "Mã số thuế không hợp lệ."}
        opts = dict(options or {})
        source = str(opts.get("source") or "dvc").strip().lower()
        if source not in ("dvc", "tdt"):
            source = "dvc"

        companies = {c["mst"]: c for c in self.db.list_companies()}
        company = companies.get(norm_mst)
        if not company:
            return {"ok": False, "code": "company_not_found", "message": f"Không tìm thấy công ty MST {norm_mst}."}

        self._stop_event.clear()
        auth_res = self.auth.ensure_authenticated(
            norm_mst,
            portal=source,
            force_relogin=False,
            stop_event=self._stop_event,
        )
        if not auth_res.get("ok"):
            return auth_res

        res = self.hoso_pipeline.download_rows_for_company(
            company,
            {**opts, "source": source},
            self._stop_event,
            session=auth_res.get("session"),
        )
        res["sessionStatuses"] = self.auth.get_session_statuses()
        return res

    # ------------------------------------------------------------------
    # Cài đặt, Tài nguyên cục bộ (ONNX + ảnh nền Trống đồng) & Hộp thoại hệ thống
    # ------------------------------------------------------------------

    def get_asset_status(self) -> dict[str, Any]:
        assets_dir = get_assets_dir()
        bundled_dir = get_bundled_assets_dir()
        settings = self.db.get_settings()
        onnx_path = str(settings.get("onnxModelPath") or "").strip()
        resolved_onnx = self.auth.onnx_solver.resolve_model_path(onnx_path)

        bg_path = assets_dir / "viewinvoice-bg.jpg"
        if not bg_path.is_file() and (bundled_dir / "viewinvoice-bg.jpg").is_file():
            bg_path = bundled_dir / "viewinvoice-bg.jpg"

        sign_path = assets_dir / "sign-check.jpg"
        if not sign_path.is_file() and (bundled_dir / "sign-check.jpg").is_file():
            sign_path = bundled_dir / "sign-check.jpg"

        return {
            "assetsDir": str(assets_dir),
            "onnxReady": resolved_onnx.is_file(),
            "onnxPath": str(resolved_onnx) if resolved_onnx.is_file() else onnx_path,
            "bgImageReady": bg_path.is_file(),
            "bgImagePath": str(bg_path),
            "signImageReady": sign_path.is_file(),
            "signImagePath": str(sign_path),
        }

    def get_settings(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        assets = self.get_asset_status()
        settings["bgImageCached"] = assets["bgImageReady"]
        settings["signImageCached"] = assets["signImageReady"]
        return settings

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        updated = self.db.save_settings(patch or {})
        return {
            "ok": True,
            "settings": updated,
            "assets": self.get_asset_status(),
            "captchaSolver": self.auth.get_solver_status(),
        }

    def pick_output_dir(self) -> dict[str, Any]:
        """Mở hộp thoại chọn thư mục gốc Windows (chỉ hoạt động khi chạy trong PyWebView)."""
        if self._window is None:
            return {"ok": False, "message": "Hộp thoại hệ thống chỉ khả dụng trên ứng dụng Windows."}
        try:
            import webview  # type: ignore

            file_dialog_enum = getattr(webview, "FileDialog", None)
            folder_mode = (
                getattr(file_dialog_enum, "FOLDER", None)
                if file_dialog_enum is not None
                else None
            ) or getattr(webview, "FOLDER_DIALOG", 20)
            result = self._window.create_file_dialog(folder_mode)
            if result and len(result) > 0:
                chosen = str(result[0])
                updated = self.db.save_settings({"outputDir": chosen})
                return {"ok": True, "path": chosen, "settings": updated}
            return {"ok": False, "cancelled": True}
        except Exception as err:
            return {"ok": False, "message": str(err)}

    def pick_onnx_model(self) -> dict[str, Any]:
        """Cho phép người dùng chọn tệp `ddddocr_old.onnx` từ máy tính nếu chưa có trong thư mục assets."""
        if self._window is None:
            return {"ok": False, "message": "Hộp thoại chọn tệp chỉ khả dụng trên ứng dụng Windows."}
        try:
            import webview  # type: ignore

            file_dialog_enum = getattr(webview, "FileDialog", None)
            open_mode = (
                getattr(file_dialog_enum, "OPEN", None)
                if file_dialog_enum is not None
                else None
            ) or getattr(webview, "OPEN_DIALOG", 10)
            result = self._window.create_file_dialog(
                open_mode,
                allow_multiple=False,
                file_types=("Mô hình ONNX (*.onnx)", "Tất cả tệp (*.*)"),
            )
            if result and len(result) > 0:
                chosen = str(result[0])
                updated = self.db.save_settings({"onnxModelPath": chosen})
                return {
                    "ok": True,
                    "path": chosen,
                    "settings": updated,
                    "assets": self.get_asset_status(),
                    "captchaSolver": self.auth.get_solver_status(),
                }
            return {"ok": False, "cancelled": True}
        except Exception as err:
            return {"ok": False, "message": str(err)}

    def open_folder_in_explorer(self, folder_path: str) -> dict[str, Any]:
        target = Path(str(folder_path or "")).expanduser()
        if not target.exists():
            return {"ok": False, "message": "Thư mục chưa tồn tại trên đĩa."}
        try:
            if sys.platform == "win32":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {"ok": True}
        except Exception as err:
            return {"ok": False, "message": str(err)}

    # ------------------------------------------------------------------
    # Điều khiển luồng nền (cờ dừng an toàn)
    # ------------------------------------------------------------------

    def request_stop(self) -> dict[str, Any]:
        """Đặt cờ `threading.Event` để ngắt ngay tiến trình nền mà vẫn giữ nguyên dữ liệu đã tải."""
        self._stop_event.set()
        self.queue.request_stop()
        return {"ok": True}

    def is_stop_requested(self) -> bool:
        return self._stop_event.is_set()
