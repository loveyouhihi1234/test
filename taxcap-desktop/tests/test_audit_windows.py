"""Bộ kiểm thử hồi quy kiểm tra toàn diện bản phát hành Windows (.bat, PyWebView, API, bản quyền, ZIP)."""

from __future__ import annotations

import base64
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

DESKTOP_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = DESKTOP_ROOT.parent
if str(DESKTOP_ROOT) not in sys.path:
    sys.path.insert(0, str(DESKTOP_ROOT))

from core.auth.api_auth import HDDT_AUTH_URL, HDDT_CAPTCHA_URL, HDDT_PROFILE_URL
from core.auth.auth_manager import AuthManager
from core.bridge import TaxCapDesktopApi
from core.hddt.client import HddtApiClient, HttpResponseData
from core.hddt.pipeline import HddtCompanyPipeline
from core.license.manager import LicenseManager
from core.queue.multi_mst import MultiMstQueueRunner
from core.storage.database import TaxCapDatabase


class TestWindowsReleaseAudit(unittest.TestCase):
    def test_bat_launcher_crlf_and_safe_cmd_syntax(self) -> None:
        bat_path = DESKTOP_ROOT / "Chay_TaxCap_Desktop.bat"
        raw = bat_path.read_bytes()

        # 1. Phải dùng đúng chuẩn xuống dòng Windows CRLF (\r\n), không có bare LF
        self.assertGreater(raw.count(b"\r\n"), 40)
        self.assertEqual(raw.replace(b"\r\n", b"").count(b"\n"), 0)

        text = raw.decode("ascii")
        lines = text.splitlines()

        # 2. Không dùng khối ngoặc đơn đa dòng `if ... (` để tránh cmd.exe văng lỗi cú pháp khi gặp dấu `)`
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.lower().startswith("if ") and stripped.endswith("("):
                self.fail(f"Dòng {idx} chứa khối if (...) dễ gây văng cmd.exe: {line}")

        # 3. Đảm bảo có đủ nhãn bảo vệ pause khi thiếu Python, lỗi venv, lỗi pip và lỗi chạy app.py
        for marker in (":NO_PYTHON", ":VENV_FAIL", ":DEPS_FAIL", ":APP_ERROR", "pause"):
            self.assertIn(marker, text)

    def test_app_py_uses_local_http_server_and_crash_log(self) -> None:
        app_src = (DESKTOP_ROOT / "app.py").read_text(encoding="utf-8")
        # Tuyệt đối không mở ui_dist/index.html bằng file:// (Edge WebView2 sẽ chặn CORS module script)
        self.assertNotIn("index_html.as_uri()", app_src)
        self.assertIn("http_server=use_local_http", app_src)
        self.assertIn("taxcap_error.log", app_src)

    def test_hddt_auth_endpoints_have_api_prefix(self) -> None:
        self.assertEqual(HDDT_CAPTCHA_URL, "https://hoadondientu.gdt.gov.vn/api/captcha")
        self.assertEqual(
            HDDT_AUTH_URL,
            "https://hoadondientu.gdt.gov.vn/api/security-taxpayer/authenticate",
        )
        self.assertEqual(
            HDDT_PROFILE_URL,
            "https://hoadondientu.gdt.gov.vn/api/security-taxpayer/profile",
        )

    def test_requirements_has_no_unused_cpp_build_deps(self) -> None:
        req = (DESKTOP_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("lxml", req)
        self.assertNotIn("beautifulsoup4", req)
        for core_pkg in ("pywebview", "requests", "websocket-client", "openpyxl", "pypdf", "pillow"):
            self.assertIn(core_pkg, req)

    def test_license_manager_check_mst_allowed_enforced_in_hddt_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = TaxCapDatabase(Path(tmp) / "audit.db")
            lic = LicenseManager(db)
            self.assertTrue(hasattr(lic, "check_mst_allowed"))

            db.upsert_company({"mst": "0101234567", "name": "Công ty Vượt MST", "entityType": "DN"})
            auth = AuthManager(db)
            hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode("ascii").rstrip("=")
            pld = (
                base64.urlsafe_b64encode(json.dumps({"sub": "0101234567", "exp": 4_102_444_800}).encode())
                .decode("ascii")
                .rstrip("=")
            )
            auth.set_manual_session("0101234567", hddt_jwt=f"{hdr}.{pld}.sig")

            class _BlockMstLicense:
                def check_mst_allowed(self, mst: str, feature: str = "hddt") -> dict[str, Any]:
                    return {"ok": False, "reason": "MST_LIMIT", "message": f"Vượt giới hạn MST ({mst})"}

                def record_usage(self, feature: str, amount: int = 1) -> None:
                    pass

            pipeline = HddtCompanyPipeline(
                db,
                auth_manager=auth,
                license_manager=_BlockMstLicense(),
                client_factory=lambda token, assets_dir: HddtApiClient(
                    token=token,
                    http_transport=lambda _m, _u, _h, _t: HttpResponseData(200, {}, b"{}"),
                    sleep_fn=lambda _s, _e: False,
                    min_gap_sec=0.0,
                    assets_dir=assets_dir,
                ),
            )
            runner = MultiMstQueueRunner(db, auth, company_task_handler=pipeline.run_for_company)
            snap = runner.run_sync(["0101234567"], portal="hddt", options={"fromDate": "2026-01-01", "toDate": "2026-01-31"})
            self.assertEqual(snap["items"][0]["status"], "attention")
            self.assertIn("Vượt giới hạn MST", snap["items"][0]["note"])

    def test_bridge_save_settings_returns_updated_assets_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = TaxCapDatabase(Path(tmp) / "bridge.db")
            fake_onnx = Path(tmp) / "ddddocr_old.onnx"
            fake_onnx.write_bytes(b"ONNX_STUB")

            api = TaxCapDesktopApi(db=db)
            res = api.save_settings({"onnxModelPath": str(fake_onnx)})
            self.assertTrue(res["ok"])
            self.assertTrue(res["assets"]["onnxReady"])
            self.assertEqual(res["assets"]["onnxPath"], str(fake_onnx))

    def test_zip_packager_full_archive_integrity_and_bat_crlf(self) -> None:
        node_script = (
            "const { buildSourceBundleZip } = require('./zip-packager.js');"
            "const pkg = buildSourceBundleZip('full', process.cwd());"
            "process.stdout.write(pkg.buffer);"
        )
        proc = subprocess.run(
            ["node", "-e", node_script],
            capture_output=True,
            cwd=str(WORKSPACE_ROOT),
            check=True,
        )
        with zipfile.ZipFile(io.BytesIO(proc.stdout), "r") as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            self.assertIn("taxcap-desktop/Chay_TaxCap_Desktop.bat", names)
            self.assertIn("taxcap-desktop/app.py", names)
            self.assertIn("taxcap-desktop/ui_dist/index.html", names)
            self.assertIn("extension-captcha/manifest.json", names)
            self.assertIn("extension-captcha/sidepanel.html", names)
            # Xác nhận bản đóng gói ZIP vẫn giữ nguyên byte CRLF của Chay_TaxCap_Desktop.bat
            bat_bytes = zf.read("taxcap-desktop/Chay_TaxCap_Desktop.bat")
            self.assertGreater(bat_bytes.count(b"\r\n"), 40)
            self.assertEqual(bat_bytes.replace(b"\r\n", b"").count(b"\n"), 0)
            # Đảm bảo không có tệp rác hay bí mật lọt vào ZIP
            for n in names:
                self.assertFalse(re.search(r"(^|/)(node_modules|__pycache__|\.venv|\.env|\.git)(/|$)", n), n)


if __name__ == "__main__":
    unittest.main()
