"""Kiểm thử đơn vị Chặng 3 — Bộ giải Captcha SVG/ONNX, Xác thực 3 lớp & Hàng đợi Multi-MST chịu lỗi."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

DESKTOP_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = DESKTOP_ROOT.parent
if str(DESKTOP_ROOT) not in sys.path:
    sys.path.insert(0, str(DESKTOP_ROOT))

from core.auth.api_auth import HttpResponse, login_dvc_api, login_hddt_api
from core.auth.auth_manager import AuthManager
from core.auth.manual_auth import apply_manual_session, parse_manual_cookie_header, parse_manual_jwt
from core.auth.session_store import PortalSession, SessionStore
from core.auth.webview_auth import validate_portal_url
from core.bridge import TaxCapDesktopApi
from core.captcha.onnx_solver import (
    OnnxCaptchaSolver,
    compute_resized_width,
    decode_ctc,
    normalize_gray_to_float,
    postprocess_captcha,
    rgba_to_l24_gray,
)
from core.captcha.svg_solver import SvgCaptchaSolver, solve_hddt_svg
from core.queue.multi_mst import MultiMstQueueRunner
from core.storage.database import TaxCapDatabase


def _make_jwt(payload: dict[str, Any]) -> str:
    def _b64(obj: dict[str, Any]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    header = _b64({"alg": "HS512", "typ": "JWT"})
    body = _b64(payload)
    return f"{header}.{body}.signature_stub_123456"


def _build_synthetic_tier1_svg(word: str, solver: SvgCaptchaSolver) -> str:
    """Dựng chuỗi SVG captcha giống thật từ chính bảng mẫu font (kèm đường nhiễu fill='none' & xáo thứ tự DOM)."""
    by_ch = {t["ch"]: t for t in solver.templates}
    paths: list[str] = []
    scale = 28.0
    for idx, ch in enumerate(word):
        tpl = by_ch[ch]
        cmds = tpl["cmds"]
        pts = tpl["pts"]
        dx = 15.0 + idx * 34.0
        dy = 8.0 + (idx % 2) * 3.0
        # Tái dựng chuỗi d theo đúng số lượng tọa độ cho mỗi lệnh (M/L: 2 số, Q: 4 số, Z: 0 số)
        tokens: list[str] = []
        p_idx = 0
        for cmd in cmds:
            if cmd in ("M", "L"):
                x = pts[p_idx] * scale + dx
                y = pts[p_idx + 1] * scale + dy
                p_idx += 2
                tokens.append(f"{cmd}{x:.3f} {y:.3f}")
            elif cmd == "Q":
                x1 = pts[p_idx] * scale + dx
                y1 = pts[p_idx + 1] * scale + dy
                x2 = pts[p_idx + 2] * scale + dx
                y2 = pts[p_idx + 3] * scale + dy
                p_idx += 4
                tokens.append(f"Q{x1:.3f} {y1:.3f} {x2:.3f} {y2:.3f}")
            elif cmd == "Z":
                tokens.append("Z")
        paths.append(f'<path fill="#1e293b" d="{" ".join(tokens)}"/>')

    # Xáo thứ tự <path> trong DOM để kiểm tra sắp xếp trái -> phải theo cx, đồng thời chèn đường nhiễu fill="none"
    shuffled = list(reversed(paths))
    noise = '<path fill="none" stroke="#64748b" d="M5 10 Q90 35 180 12"/>'
    noise_style = '<path style="fill:none;stroke:#94a3b8" d="M2 30 Q80 5 190 25"/>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="220" height="48">{noise}{"".join(shuffled)}{noise_style}</svg>'


def _build_synthetic_tier2_svg(word: str, solver: SvgCaptchaSolver) -> str:
    """Dựng SVG chứa đúng chữ ký M/Q/Z trong `bang_svg.json` để kiểm tra dự phòng Tầng 2."""
    sig_by_ch = {v: k for k, v in solver.bang_svg.items()}
    paths: list[str] = []
    for idx, ch in enumerate(word):
        sig = sig_by_ch[ch]
        base_x = 12.0 + idx * 28.0
        parts: list[str] = []
        for cmd in sig:
            if cmd == "M":
                parts.append(f"M{base_x:.1f} 10")
            elif cmd == "Q":
                parts.append(f"Q{base_x + 4:.1f} 12 {base_x + 8:.1f} 20")
            elif cmd == "Z":
                parts.append("Z")
        paths.append(f'<path fill="#0f172a" d="{" ".join(parts)}"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg">{"".join(reversed(paths))}</svg>'


class FakeHttpClient:
    """HTTP client giả lập theo kịch bản tuần tự cho unit test không cần mạng."""

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> HttpResponse:
        call = {"method": method, "url": url, **kwargs}
        self.calls.append(call)
        return self._handler(call, len(self.calls))


class Stage3TestSuite(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "taxcap_stage3.db"
        self.db = TaxCapDatabase(db_path=self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_svg_solver_tier1_and_node_parity(self) -> None:
        solver = SvgCaptchaSolver()
        status = solver.get_status()
        self.assertTrue(status["ready"])
        self.assertEqual(status["templateCount"], 62)
        self.assertEqual(status["signatureCount"], 30)

        expected = "A7K2M9"
        svg = _build_synthetic_tier1_svg(expected, solver)
        b64_uri = "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")

        py_res = solve_hddt_svg(b64_uri)
        self.assertTrue(py_res["ok"])
        self.assertEqual(py_res["text"], expected)
        self.assertEqual(py_res["source"], "svg-local")
        self.assertGreaterEqual(py_res["confidence"], 95)

        # Đối chiếu 1-1 với bản JavaScript gốc (content/captcha-svg.js)
        node_script = (
            "const fs = require('fs'), vm = require('vm');"
            "const ctx = { self: {} };"
            "vm.runInNewContext(fs.readFileSync('content/captcha-svg-templates.js', 'utf8'), ctx);"
            "vm.runInNewContext(fs.readFileSync('content/captcha-svg.js', 'utf8'), ctx);"
            "const svg = fs.readFileSync(0, 'utf8');"
            "const out = ctx.self.SvgCaptcha.solve(svg);"
            "console.log(JSON.stringify({ text: out.text, confidence: out.confidence }));"
        )
        proc = subprocess.run(
            ["node", "-e", node_script],
            input=svg,
            text=True,
            capture_output=True,
            cwd=str(WORKSPACE_ROOT),
            check=True,
        )
        js_out = json.loads(proc.stdout.strip())
        self.assertEqual(py_res["text"], js_out["text"])
        self.assertEqual(py_res["confidence"], js_out["confidence"])

    def test_svg_solver_tier2_bang_svg_and_node_parity(self) -> None:
        solver = SvgCaptchaSolver()
        expected = "3G5KW"
        svg = _build_synthetic_tier2_svg(expected, solver)

        py_res = solver.solve(svg, skip_tier1=True)
        self.assertTrue(py_res["ok"])
        self.assertEqual(py_res["text"], expected)
        self.assertEqual(py_res["source"], "svg-sig")
        self.assertEqual(py_res["confidence"], 95)

        node_script = (
            "const fs = require('fs'), vm = require('vm');"
            "const ctx = { globalThis: {} };"
            "vm.runInNewContext(fs.readFileSync('content/bang_svg.js', 'utf8'), ctx);"
            "vm.runInNewContext(fs.readFileSync('content/giai_svg.js', 'utf8'), ctx);"
            "const svg = fs.readFileSync(0, 'utf8');"
            "console.log(JSON.stringify(ctx.globalThis.giaiSvg(svg)));"
        )
        proc = subprocess.run(
            ["node", "-e", node_script],
            input=svg,
            text=True,
            capture_output=True,
            cwd=str(WORKSPACE_ROOT),
            check=True,
        )
        js_out = json.loads(proc.stdout.strip())
        self.assertEqual(py_res["text"], js_out["ma"])

    def test_onnx_preprocessing_ctc_and_postprocess_parity(self) -> None:
        self.assertEqual(compute_resized_width(150, 50, 64), 192)
        self.assertEqual(rgba_to_l24_gray(255, 0, 0), 76)
        self.assertEqual(rgba_to_l24_gray(0, 255, 0), 150)
        self.assertAlmostEqual(normalize_gray_to_float([0, 255])[1], 1.0)

        # Kiểm tra giải mã CTC (blank=0, gộp ký tự lặp liên tiếp, giữ ký tự giống nhau cách bởi blank)
        charset = ["", "A", "B", "7"]
        # Chuỗi argmax: [1(A), 1(A), 0(blank), 1(A), 2(B), 3(7), 3(7)] -> "AAB7"
        seq = [1, 1, 0, 1, 2, 3, 3]
        logits: list[float] = []
        for idx in seq:
            row = [0.0] * len(charset)
            row[idx] = 5.0
            logits.extend(row)

        decoded = decode_ctc(logits, [len(seq), 1, len(charset)], charset)
        self.assertEqual(decoded, "AAB7")

        # Đối chiếu trực tiếp với tien_ich_png.js trong Node
        node_script = (
            "const QltPng = require('./tien_ich_png.js');"
            "const payload = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
            "const ctc = QltPng.giaiCTC(payload.logits, payload.dims, payload.charset);"
            "const gray = QltPng.xamNhuPillow(new Uint8Array([255,0,0,255, 0,255,0,255]));"
            "console.log(JSON.stringify({"
            "  ctc,"
            "  gray: Array.from(gray),"
            "  hddt: QltPng.hauXuLy('hddt', ' a7-k2m '),"
            "  dvc: QltPng.hauXuLy('dichvucong', 'ab12c'),"
            "  tracuunnt: QltPng.hauXuLy('tracuunnt', ' AB12 '),"
            "  einvoice: QltPng.hauXuLy('einvoice_vn', '12ab-cd34')"
            "}));"
        )
        proc = subprocess.run(
            ["node", "-e", node_script],
            input=json.dumps({"logits": logits, "dims": [len(seq), 1, len(charset)], "charset": charset}),
            text=True,
            capture_output=True,
            cwd=str(WORKSPACE_ROOT),
            check=True,
        )
        js_out = json.loads(proc.stdout.strip())
        self.assertEqual(decoded, js_out["ctc"])
        self.assertEqual([rgba_to_l24_gray(255, 0, 0), rgba_to_l24_gray(0, 255, 0)], js_out["gray"])
        self.assertEqual(postprocess_captcha("hddt", " a7-k2m "), js_out["hddt"])
        self.assertEqual(postprocess_captcha("dichvucong", "ab12c"), js_out["dvc"])
        self.assertEqual(postprocess_captcha("tracuunnt", " AB12 "), js_out["tracuunnt"])
        self.assertEqual(postprocess_captcha("einvoice_vn", "12ab-cd34"), js_out["einvoice"])

        # Kiểm tra xử lý an toàn khi thiếu file ddddocr_old.onnx
        missing_solver = OnnxCaptchaSolver(model_path=Path(self.tmpdir.name) / "khong_ton_tai.onnx")
        res = missing_solver.solve_bytes(b"fake-png-bytes", portal="dichvucong")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "missing_model")

    def test_manual_auth_layer3_and_secret_redaction(self) -> None:
        store = SessionStore()
        future_exp = int(time.time()) + 3600
        valid_jwt = _make_jwt({"sub": "0101234567", "exp": future_exp})
        expired_jwt = _make_jwt({"sub": "0101234567", "exp": int(time.time()) - 120})

        # Chặn JWT hết hạn & CRLF injection
        with self.assertRaises(ValueError):
            parse_manual_jwt(expired_jwt)
        with self.assertRaises(ValueError):
            parse_manual_jwt(valid_jwt + "\r\nX-Injected: 1")
        with self.assertRaises(ValueError):
            parse_manual_cookie_header("JSESSIONID=abc\r\nSet-Cookie: evil=1")

        # Áp dụng thành công Lớp 3 (tự cắt tiền tố Bearer & Cookie:)
        res = apply_manual_session(
            store,
            "0101234567",
            hddt_jwt=f"Bearer {valid_jwt}",
            dvc_cookie="Cookie: JSESSIONID=xyz_secret_cookie; XSRF-TOKEN=csrf_secret_123",
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["appliedPortals"], ["hddt", "dvc"])

        # Bảo mật: repr() và to_public_dict() TUYỆT ĐỐI không lộ chuỗi JWT hoặc cookie gốc
        hddt_sess = store.get_session("0101234567", "hddt")
        dvc_sess = store.get_session("0101234567", "dvc")
        assert hddt_sess is not None and dvc_sess is not None
        self.assertNotIn(valid_jwt, repr(hddt_sess))
        self.assertNotIn(valid_jwt, json.dumps(hddt_sess.to_public_dict()))
        self.assertNotIn("xyz_secret_cookie", repr(dvc_sess))
        self.assertNotIn("xyz_secret_cookie", json.dumps(dvc_sess.to_public_dict()))
        self.assertNotIn("csrf_secret_123", json.dumps(dvc_sess.to_public_dict()))

        # Kiểm tra allowlist WebView2 (chặn tuyệt đối tên miền lạ & HTTP thường)
        self.assertTrue(validate_portal_url("https://hoadondientu.gdt.gov.vn/", "hddt"))
        self.assertTrue(validate_portal_url("https://dichvucong.gdt.gov.vn/tthc/homelogin", "dvc"))
        self.assertFalse(validate_portal_url("http://hoadondientu.gdt.gov.vn/", "hddt"))
        self.assertFalse(validate_portal_url("https://evil.example.com/phishing", "hddt"))

    def test_layer1_hddt_captcha_retry_and_password_stop(self) -> None:
        solver = SvgCaptchaSolver()
        svg_1 = _build_synthetic_tier1_svg("B4N8P2", solver)
        svg_2 = _build_synthetic_tier1_svg("C9T3V6", solver)
        future_jwt = _make_jwt({"username": "0101234567", "exp": int(time.time()) + 7200})

        # Kịch bản 1: Lần 1 báo sai Captcha -> tự tải Captcha mới & đăng nhập thành công ở lần 2
        auth_attempts = 0

        def handler_retry(call: dict[str, Any], _n: int) -> HttpResponse:
            nonlocal auth_attempts
            if call["url"].endswith("/api/captcha"):
                svg = svg_1 if auth_attempts == 0 else svg_2
                return HttpResponse(
                    status_code=200,
                    body=json.dumps({"key": f"ckey_{auth_attempts + 1}", "content": svg}).encode("utf-8"),
                )
            auth_attempts += 1
            if auth_attempts == 1:
                self.assertEqual(call["json_body"]["cvalue"], "B4N8P2")
                return HttpResponse(
                    status_code=400,
                    body=json.dumps({"message": "Mã captcha không chính xác"}).encode("utf-8"),
                )
            self.assertEqual(call["json_body"]["cvalue"], "C9T3V6")
            self.assertIn("request-id", call["headers"])
            return HttpResponse(
                status_code=200,
                body=json.dumps({"token": future_jwt}).encode("utf-8"),
            )

        res = login_hddt_api("0101234567", "MatKhauDung123", solver, http_client=FakeHttpClient(handler_retry))
        self.assertTrue(res["ok"])
        self.assertEqual(res["layer"], 1)
        self.assertEqual(res["attempts"], 2)
        self.assertEqual(res["jwtToken"], future_jwt)

        # Kịch bản 2: Sai mật khẩu -> DỪNG NGAY Ở LẦN 1, tuyệt đối không thử lặp gây khóa tài khoản!
        wrong_pwd_client = FakeHttpClient(
            lambda call, _n: (
                HttpResponse(200, json.dumps({"key": "k1", "content": svg_1}).encode("utf-8"))
                if call["url"].endswith("/api/captcha")
                else HttpResponse(401, json.dumps({"message": "Tên đăng nhập hoặc mật khẩu không đúng"}).encode("utf-8"))
            )
        )
        res_bad = login_hddt_api("0101234567", "SaiMatKhau", solver, http_client=wrong_pwd_client)
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["code"], "invalid_credentials")
        self.assertEqual(len(wrong_pwd_client.calls), 2)  # Chỉ đúng 1 GET captcha + 1 POST auth

        # Kịch bản 3: DVC yêu cầu VNeID -> tự động trả requiresWebview=True
        vneid_client = FakeHttpClient(
            lambda _call, _n: HttpResponse(
                200,
                b"<html><body><h1>Dang nhap bang tai khoan dinh danh dien tu VNeID</h1></body></html>",
                url="https://dichvucong.gdt.gov.vn/tthc/homelogin",
            )
        )
        dvc_res = login_dvc_api("0101234567-ql", "pwd", OnnxCaptchaSolver(), http_client=vneid_client)
        self.assertFalse(dvc_res["ok"])
        self.assertTrue(dvc_res["requiresWebview"])
        self.assertEqual(dvc_res["code"], "vneid_required")

    def test_multi_mst_fault_isolation_and_immediate_stop(self) -> None:
        # Tạo 3 công ty: A (có mật khẩu HDDT), B (thiếu mật khẩu -> lỗi), C (đã có phiên RAM Lớp 3)
        self.db.upsert_company(
            {"mst": "0101234567", "name": "Công ty A", "hddtUsername": "0101234567", "hddtPassword": "ok_password"}
        )
        self.db.upsert_company({"mst": "0202222222", "name": "Công ty B (thiếu mật khẩu)", "hddtUsername": "0202222222"})
        self.db.upsert_company({"mst": "0303333333", "name": "Công ty C (Lớp 3 RAM)", "hddtUsername": "0303333333"})

        solver = SvgCaptchaSolver()
        svg_ok = _build_synthetic_tier1_svg("H6M4R8", solver)
        jwt_a = _make_jwt({"username": "0101234567", "exp": int(time.time()) + 3600})
        jwt_c = _make_jwt({"username": "0303333333", "exp": int(time.time()) + 3600})

        def mock_factory():
            return FakeHttpClient(
                lambda call, _n: (
                    HttpResponse(200, json.dumps({"key": "k_a", "content": svg_ok}).encode("utf-8"))
                    if call["url"].endswith("/api/captcha")
                    else HttpResponse(200, json.dumps({"token": jwt_a}).encode("utf-8"))
                )
            )

        auth = AuthManager(self.db, svg_solver=solver, http_client_factory=mock_factory)
        auth.set_manual_session("0303333333", hddt_jwt=jwt_c)

        events: list[tuple[str, dict[str, Any]]] = []
        runner = MultiMstQueueRunner(self.db, auth, emit_event=lambda t, p: events.append((t, p)))
        report = runner.run_sync(["0101234567", "0202222222", "0303333333"], portal="hddt")

        by_mst = {it["mst"]: it for it in report["items"]}
        self.assertEqual(by_mst["0101234567"]["status"], "done")
        self.assertEqual(by_mst["0101234567"]["layer"], 1)
        self.assertEqual(by_mst["0202222222"]["status"], "attention")  # Cô lập lỗi, KHÔNG dừng cả lô
        self.assertEqual(by_mst["0303333333"]["status"], "done")
        self.assertEqual(by_mst["0303333333"]["layer"], 3)
        self.assertEqual(report["summary"]["done"], 2)
        self.assertEqual(report["summary"]["attention"], 1)
        self.assertTrue(any(evt == "batch_completed" for evt, _ in events))

        # Kiểm tra Dừng tức thì (`request_stop`) giữa lô: công ty 1 giữ nguyên done, công ty 2 & 3 -> stopped
        def slow_handler(company: dict[str, Any], _sess: dict[str, Any], _opts: dict[str, Any], stop_ev: threading.Event):
            if company["mst"] == "0101234567":
                # Sau khi hoàn tất công ty 1, đặt cờ dừng ngay trước khi sang công ty 2
                stop_runner.request_stop()
                return {"ok": True, "processedCount": 12, "message": "Xong công ty 1"}
            if stop_ev.is_set():
                return {"ok": False, "code": "stopped", "message": "Đã dừng"}
            return {"ok": True, "processedCount": 0, "message": "Xong"}

        stop_runner = MultiMstQueueRunner(self.db, auth, company_task_handler=slow_handler)
        stop_report = stop_runner.run_sync(["0101234567", "0303333333"], portal="hddt")
        stop_by_mst = {it["mst"]: it for it in stop_report["items"]}
        self.assertEqual(stop_by_mst["0101234567"]["status"], "done")
        self.assertEqual(stop_by_mst["0101234567"]["processedCount"], 12)
        self.assertEqual(stop_by_mst["0303333333"]["status"], "stopped")

    def test_bridge_stage3_api_integration(self) -> None:
        from core.hddt.client import HddtApiClient, HttpResponseData
        from core.hddt.pipeline import HddtCompanyPipeline

        mock_pipeline = HddtCompanyPipeline(
            self.db,
            client_factory=lambda token, assets_dir: HddtApiClient(
                token=token,
                http_transport=lambda _m, _u, _h, _t: HttpResponseData(
                    200,
                    {"content-type": "application/json"},
                    b'{"datas":[],"state":""}',
                ),
                sleep_fn=lambda _s, _e: False,
                min_gap_sec=0.0,
                assets_dir=assets_dir,
            ),
        )
        api = TaxCapDesktopApi(db=self.db, hddt_pipeline=mock_pipeline)
        api.save_company({"mst": "0109998888", "name": "Công ty Bridge Test", "entityType": "DN"})

        boot = api.get_bootstrap_state()
        self.assertTrue(boot["ok"])
        self.assertTrue(boot["captchaSolver"]["svg"]["ready"])
        self.assertEqual(boot["captchaSolver"]["svg"]["templateCount"], 62)

        jwt_val = _make_jwt({"sub": "0109998888", "exp": int(time.time()) + 3600})
        set_res = api.set_manual_session("0109998888", hddt_jwt=jwt_val)
        self.assertTrue(set_res["ok"])
        self.assertTrue(set_res["sessionStatuses"]["0109998888"]["hddt"]["authenticated"])

        start_res = api.start_multi_mst_batch(["0109998888"], portal="hddt", options={"fromDate": "2026-01-01", "toDate": "2026-03-31"})
        self.assertTrue(start_res["ok"])

        # Chờ luồng nền hoàn tất (tối đa 2 giây)
        deadline = time.time() + 2.0
        snap = api.get_batch_status()
        while snap["running"] and time.time() < deadline:
            time.sleep(0.05)
            snap = api.get_batch_status()

        self.assertFalse(snap["running"])
        self.assertEqual(snap["summary"]["done"], 1)

        cleared = api.clear_manual_session("0109998888")
        self.assertTrue(cleared["ok"])
        self.assertNotIn("0109998888", cleared["sessionStatuses"])


if __name__ == "__main__":
    unittest.main()
