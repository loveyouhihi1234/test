"""Bộ kiểm thử đơn vị và tích hợp cho Chặng 5 (Phân hệ Hồ sơ thuế DVC & Thuế điện tử)."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.auth.auth_manager import AuthManager
from core.bridge import TaxCapDesktopApi
from core.hoso.client import GdtHosoClient, HosoApiError, HttpResponse
from core.hoso.parser import (
    build_hoso_filename,
    folder_of,
    is_rejected_status,
    parse_detail_page_html,
    parse_search_page_html,
    parse_search_results_html,
    safe_hoso_name,
    validate_hoso_date_range,
)
from core.hoso.pipeline import HosoCompanyPipeline
from core.storage.database import TaxCapDatabase


SAMPLE_SEARCH_PAGE_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta name="csrf-token" content="csrf-token-9988" />
  <meta name="csrf-header" content="X-CSRF-GDT" />
</head>
<body>
  <div class="user-header">
    <span class="user-name"><span class="ten_dn">Công ty TNHH Thương mại &amp; Dịch vụ An Phát</span></span>
    <span data-mst="0101234567-ql"></span>
  </div>
  <form id="form_search_tdt" action="/tthc/tchs/search-tdt" method="POST">
    <input type="hidden" name="loaiTraCuu" value="ETAX" />
    <input type="text" name="tuNgay_tdt" value="" />
    <input type="text" name="denNgay_tdt" value="" />
    <select name="maToKhai_tdt">
      <option value="">-- Tất cả --</option>
      <option value="842">01/GTGT - Tờ khai thuế GTGT (TT80/2021)</option>
      <option value="894">05/KK-TNCN - Tờ khai khấu trừ thuế TNCN</option>
    </select>
  </form>
  <form id="form-search-advanced" action="/tthc/ho-so/search" method="GET">
    <input type="hidden" name="status" value="ALL" />
    <input type="text" name="tuNgay" value="" />
    <input type="text" name="denNgay" value="" />
    <input type="text" name="maToKhai" value="" />
  </form>
</body>
</html>"""

SAMPLE_DVC_PAGE1_HTML = """<div>
  <table>
    <tbody>
      <tr>
        <td>1</td><td><input type="checkbox" /></td>
        <td><a data-ma-ho-so="HS2025072401" data-loai="">HS2025072401</a></td>
        <td>Khai thuế GTGT</td>
        <td>01/GTGT (TT80/2021)</td>
        <td>Quý 2/2025</td>
        <td>Chính thức</td><td>0</td><td>1</td><td>CCT Đống Đa</td>
        <td>24/07/2025</td>
        <td>Được chấp nhận</td>
      </tr>
      <tr>
        <td>2</td><td><input type="checkbox" /></td>
        <td><a data-ma-ho-so="HS2025072402" data-loai="">HS2025072402</a></td>
        <td>Khai thuế GTGT</td>
        <td>01/GTGT (TT80/2021)</td>
        <td>Quý 2/2025</td>
        <td>Chính thức</td><td>0</td><td>1</td><td>CCT Đống Đa</td>
        <td>24/07/2025</td>
        <td>Không chấp nhận việc nộp HSKT điện tử</td>
      </tr>
    </tbody>
  </table>
  <div>Trang /2 - Tổng số bản ghi: 3</div>
</div>"""

SAMPLE_DVC_PAGE2_HTML = """<div>
  <table>
    <tbody>
      <tr>
        <td>3</td><td><input type="checkbox" /></td>
        <td><a data-ma-ho-so="HS2025102103" data-loai="">HS2025102103</a></td>
        <td>Khai thuế TNCN</td>
        <td>05/KK-TNCN</td>
        <td>Quý 3/2025</td>
        <td>Chính thức</td><td>0</td><td>1</td><td>CCT Đống Đa</td>
        <td>21/10/2025</td>
        <td>Được chấp nhận</td>
      </tr>
    </tbody>
  </table>
  <div>Trang /2 - Tổng số bản ghi: 3</div>
</div>"""

SAMPLE_TDT_PAGE1_HTML = """<div>
  <table>
    <tbody>
      <tr>
        <td>1</td>
        <td><a data-ma-ho-so="MHS_TDT_01" data-loai="ETAX">1102025041891204</a></td>
        <td>01/GTGT (TT80/2021)</td>
        <td>Quý 1/2025</td>
        <td>Chính thức</td><td>1</td><td>0</td>
        <td>18/04/2025</td><td>CCT Đống Đa</td>
        <td>Cơ quan thuế chấp nhận hồ sơ khai thuế điện tử</td>
      </tr>
    </tbody>
  </table>
  <div>Trang 1/ 1 — Tổng số bản ghi: 1</div>
</div>"""


def _make_detail_html(mst: str, hoso_id: str, tb_ids: list[str], *, is_tdt: bool = False) -> str:
    tdt_str = "true" if is_tdt else "false"
    loai_str = "ETAX" if is_tdt else ""
    tb_links = "\n".join(
        f'<a href="#" onclick="downloadThongBao(this)" data-id="{tid}" data-loaitracuu="{loai_str}" data-is-thue-dien-tu="{tdt_str}">Tải TB</a>'
        for tid in tb_ids
    )
    return f"""<html><body>
      <div><label>Mã số thuế</label><input value="{mst}" /></div>
      <div><label>Tên người nộp thuế</label><input value="Công ty TNHH Thương mại &amp; Dịch vụ An Phát" /></div>
      <a href="#" onclick="downloadHoSo(this)" data-mahoso="{hoso_id}" data-loaitracuu="{loai_str}" data-is-thue-dien-tu="{tdt_str}">Tải tờ khai</a>
      {tb_links}
    </body></html>"""


class _MockLicenseAllow:
    def __init__(self, *, allowed_msts: set[str] | None = None) -> None:
        self.allowed_msts = allowed_msts
        self.recorded: list[tuple[str, int]] = []

    def check_mst_allowed(self, mst: str, feature: str = "hoso") -> dict[str, Any]:
        if self.allowed_msts is not None and mst not in self.allowed_msts:
            return {"ok": False, "reason": "MST_LIMIT", "message": f"MST {mst} vượt quá giới hạn bản quyền."}
        return {"ok": True}

    def record_usage(self, feature: str, amount: int = 1) -> None:
        self.recorded.append((feature, amount))


class TestStage5HosoEngine(unittest.TestCase):
    def test_date_validation_boundary_and_filename_rules(self) -> None:
        ref_today = date(2025, 12, 31)
        # DVC hợp lệ >= 01/07/2025
        ok, err = validate_hoso_date_range("dvc", "2025-07-01", "2025-12-31", today=ref_today)
        self.assertTrue(ok, err)
        # DVC từ trước 01/07/2025 -> chặn
        ok_early, _ = validate_hoso_date_range("dvc", "2025-06-30", "2025-07-15", today=ref_today)
        self.assertFalse(ok_early)
        # TĐT hợp lệ <= 30/06/2025
        ok_tdt, err_tdt = validate_hoso_date_range("tdt", "2025-01-01", "2025-06-30", today=ref_today)
        self.assertTrue(ok_tdt, err_tdt)
        # TĐT >= 01/07/2025 -> chặn
        ok_tdt_late, _ = validate_hoso_date_range("tdt", "2025-01-01", "2025-07-01", today=ref_today)
        self.assertFalse(ok_tdt_late)
        # Quá 12 tháng -> chặn
        ok_over12, _ = validate_hoso_date_range("tdt", "2024-01-01", "2025-01-01", today=ref_today)
        self.assertFalse(ok_over12)

        # Kiểm tra đặt tên file & chống ký tự nguy hiểm / path traversal
        self.assertEqual(folder_of("dvc"), "DVC")
        self.assertEqual(folder_of("tdt"), "ThueDienTu")
        self.assertEqual(
            build_hoso_filename("20250724001", "hoso", "files_123.zip"),
            "20250724001_HoSo.zip",
        )
        self.assertEqual(
            build_hoso_filename("20250724001", "thongbao", "../../evil.xml", index=1, total_files=2),
            "20250724001_ThongBao_2.xml",
        )
        self.assertNotIn("..", safe_hoso_name("../../etc/passwd"))
        self.assertTrue(is_rejected_status("Không chấp nhận việc nộp HSKT điện tử"))
        self.assertTrue(is_rejected_status("Từ chối tiếp nhận"))
        self.assertFalse(is_rejected_status("Được chấp nhận"))

    def test_html_parsers_parity_with_gdt_api(self) -> None:
        meta = parse_search_page_html(SAMPLE_SEARCH_PAGE_HTML)
        self.assertTrue(meta["ready"])
        self.assertEqual(meta["csrfToken"], "csrf-token-9988")
        self.assertEqual(meta["csrfHeader"], "X-CSRF-GDT")
        self.assertEqual(meta["mst"], "0101234567")
        self.assertIn("An Phát", meta["company"])
        self.assertEqual(len(meta["toKhai"]), 3)
        self.assertEqual(meta["forms"]["form_search_tdt"]["action"], "/tthc/tchs/search-tdt")

        dvc_p1 = parse_search_results_html(SAMPLE_DVC_PAGE1_HTML, "dvc", page=1)
        self.assertEqual(dvc_p1["pageInfo"], {"page": None, "pages": 2, "total": 3})
        self.assertEqual(len(dvc_p1["rows"]), 2)
        self.assertEqual(dvc_p1["rows"][0]["maHoSo"], "HS2025072401")
        self.assertEqual(dvc_p1["rows"][0]["maGiaoDich"], "HS2025072401")
        self.assertFalse(dvc_p1["rows"][0]["rejected"])
        self.assertTrue(dvc_p1["rows"][1]["rejected"])

        tdt_p1 = parse_search_results_html(SAMPLE_TDT_PAGE1_HTML, "tdt", page=1)
        self.assertEqual(tdt_p1["pageInfo"], {"page": 1, "pages": 1, "total": 1})
        self.assertEqual(tdt_p1["rows"][0]["maHoSo"], "MHS_TDT_01")
        self.assertEqual(tdt_p1["rows"][0]["maGiaoDich"], "1102025041891204")
        self.assertEqual(tdt_p1["rows"][0]["loai"], "ETAX")

        det = parse_detail_page_html(_make_detail_html("0101234567", "HS2025072401", ["TB01", "TB02"]))
        self.assertEqual(det["mst"], "0101234567")
        self.assertEqual(len(det["files"]), 3)
        self.assertEqual(det["files"][0]["kind"], "hoso")
        self.assertEqual(det["files"][1]["kind"], "thongbao")
        self.assertEqual(det["files"][2]["id"], "TB02")

    def test_client_protocol_goto_page_validate_ssrf_and_stop(self) -> None:
        calls: list[tuple[str, str, dict[str, str], str]] = []
        server_page = {"current": 0}

        def fake_transport(
            method: str,
            url: str,
            headers: dict[str, str],
            body: bytes | None,
            _timeout: float,
        ) -> HttpResponse:
            parsed = urlparse(url)
            path = parsed.path
            q = parse_qs(parsed.query)
            body_str = body.decode("utf-8", errors="replace") if body else ""
            calls.append((method, path + ("?" + parsed.query if parsed.query else ""), headers, body_str))

            if path == "/tthc/tchs":
                return HttpResponse(200, SAMPLE_SEARCH_PAGE_HTML.encode("utf-8"), {}, url)
            if path == "/tthc/ho-so/search":
                p = int((q.get("page") or ["1"])[0])
                server_page["current"] = p
                # DVC phải xóa captcha khi p > 1
                if p > 1:
                    self.assertEqual((q.get("captcha") or [""])[0], "")
                html = SAMPLE_DVC_PAGE1_HTML if p == 1 else SAMPLE_DVC_PAGE2_HTML
                return HttpResponse(200, html.encode("utf-8"), {}, url)
            if path.startswith("/tthc/tchs/files/detail/"):
                ma = path.rsplit("/", 1)[-1]
                expected_page = 1 if ma in ("HS2025072401", "HS2025072402") else 2
                if server_page["current"] != expected_page:
                    return HttpResponse(500, b"Wrong page", {}, url)
                return HttpResponse(
                    200,
                    _make_detail_html("0101234567", ma, [f"TB_{ma}_1", f"TB_{ma}_2"]).encode("utf-8"),
                    {},
                    url,
                )
            if path == "/tthc/tchs/validateIdTkhai":
                return HttpResponse(200, b'"200"', {}, url)
            if path == "/tthc/tchs/downloadhoso":
                self.assertEqual(headers.get("X-CSRF-GDT"), "csrf-token-9988")
                payload = {
                    "content": base64.b64encode(b"<HSoThueDTu>XML_OK</HSoThueDTu>").decode("ascii"),
                    "fileName": "files_hoso.xml",
                    "fileType": "application/xml",
                }
                return HttpResponse(200, json.dumps(payload).encode("utf-8"), {}, url)
            if path == "/tthc/tchs/downloadthongbao":
                data = json.loads(body_str)
                if data.get("idTbao") == "TB_MISSING":
                    return HttpResponse(404, json.dumps({"message": "Không tìm thấy hồ sơ"}).encode("utf-8"), {}, url)
                payload = {
                    "content": base64.b64encode(b"%PDF-1.4 TB").decode("ascii"),
                    "fileName": "files_tb.pdf",
                    "fileType": "application/pdf",
                }
                return HttpResponse(200, json.dumps(payload).encode("utf-8"), {}, url)
            return HttpResponse(404, b"not found", {}, url)

        client = GdtHosoClient(
            cookies={"JSESSIONID": "sec-cookie-1"},
            http_transport=fake_transport,
            page_delay_s=0.0,
            file_delay_s=0.0,
            row_delay_s=0.0,
        )

        # Kiểm tra chặn SSRF nếu đường dẫn đi ra ngoài dichvucong.gdt.gov.vn
        with self.assertRaises(HosoApiError) as ctx:
            client._request("GET", "https://evil.example.com/steal")
        self.assertEqual(ctx.exception.code, "blocked_host")

        # Tra cứu 2 trang DVC
        res = client.search(source="dvc", tu_ngay="2025-07-01", den_ngay="2025-12-31", captcha="ABCD")
        self.assertEqual(len(res["rows"]), 3)
        self.assertEqual(res["total"], 3)

        # Chuyển về trang 1 trước khi gọi detail cho hồ sơ trang 1
        self.assertTrue(client.goto_page(1, force=True))
        det1 = client.fetch_detail(res["rows"][0])
        self.assertEqual(len(det1["files"]), 3)

        # Tải tờ khai (phải gọi validateIdTkhai trước downloadhoso)
        dl_hs = client.download_file(det1["files"][0])
        self.assertEqual(dl_hs["bytes"], b"<HSoThueDTu>XML_OK</HSoThueDTu>")
        self.assertTrue(any(p.startswith("/tthc/tchs/validateIdTkhai") for _, p, _, _ in calls))

        # Kiểm tra thông báo "Không tìm thấy hồ sơ"
        with self.assertRaises(HosoApiError) as miss_ctx:
            client.download_file({"kind": "thongbao", "id": "TB_MISSING", "loai": "", "tdt": False})
        self.assertEqual(miss_ctx.exception.code, "file_not_found_on_portal")

    def test_pipeline_saves_confined_files_sqlite_cache_and_license_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = TaxCapDatabase(db_path=tmp_path / "taxcap.db")
            db.save_settings({"outputDir": str(tmp_path / "Out")})
            db.upsert_company(
                {
                    "mst": "0101234567",
                    "name": "Công ty TNHH An Phát",
                    "entityType": "DN",
                    "dvcUsername": "0101234567-ql",
                }
            )
            db.upsert_company(
                {
                    "mst": "0309876543-001",
                    "name": "Chi nhánh Minh Quang",
                    "entityType": "DN",
                    "dvcUsername": "0309876543-001-ql",
                }
            )

            auth = AuthManager(db)
            auth.set_manual_session("0101234567", dvc_cookie="JSESSIONID=live_dvc_sess; XSRF-TOKEN=csrf-token-9988")

            server_page = {"current": 0}

            def fake_transport(
                method: str,
                url: str,
                _headers: dict[str, str],
                body: bytes | None,
                _timeout: float,
            ) -> HttpResponse:
                parsed = urlparse(url)
                path = parsed.path
                q = parse_qs(parsed.query)
                if path == "/tthc/tchs":
                    return HttpResponse(200, SAMPLE_SEARCH_PAGE_HTML.encode("utf-8"), {}, url)
                if path == "/tthc/ho-so/search":
                    p = int((q.get("page") or ["1"])[0])
                    server_page["current"] = p
                    html = SAMPLE_DVC_PAGE1_HTML if p == 1 else SAMPLE_DVC_PAGE2_HTML
                    return HttpResponse(200, html.encode("utf-8"), {}, url)
                if path == "/tthc/tchs/search-tdt":
                    server_page["current"] = 1
                    return HttpResponse(200, SAMPLE_TDT_PAGE1_HTML.encode("utf-8"), {}, url)
                if path.startswith("/tthc/tchs/files/detail/"):
                    ma = path.rsplit("/", 1)[-1]
                    is_tdt = ma == "MHS_TDT_01"
                    return HttpResponse(
                        200,
                        _make_detail_html("0101234567", ma, [f"TB_{ma}_1", f"TB_{ma}_2"], is_tdt=is_tdt).encode("utf-8"),
                        {},
                        url,
                    )
                if path == "/tthc/tchs/validateIdTkhai":
                    return HttpResponse(200, b'"200"', {}, url)
                if path in ("/tthc/tchs/downloadhoso", "/tthc/tchs/downloadhoso-tdt"):
                    payload = {
                        "content": base64.b64encode(b"<HSo>DATA</HSo>").decode("ascii"),
                        "fileName": "../../files_hs.xml",  # Cố tình thử path traversal từ server
                        "fileType": "application/xml",
                    }
                    return HttpResponse(200, json.dumps(payload).encode("utf-8"), {}, url)
                if path in ("/tthc/tchs/downloadthongbao", "/tthc/tchs/downloadthongbao-tdt"):
                    payload = {
                        "content": base64.b64encode(b"%PDF-1.4 OK").decode("ascii"),
                        "fileName": "files_tb.pdf",
                        "fileType": "application/pdf",
                    }
                    return HttpResponse(200, json.dumps(payload).encode("utf-8"), {}, url)
                return HttpResponse(404, b"404", {}, url)

            lic = _MockLicenseAllow(allowed_msts={"0101234567"})
            events: list[tuple[str, dict[str, Any]]] = []

            pipeline = HosoCompanyPipeline(
                db,
                auth_manager=auth,
                license_manager=lic,
                emit_event=lambda t, p: events.append((t, p)),
                client_factory=lambda **kw: GdtHosoClient(
                    cookies=kw["cookies"],
                    csrf_token=kw.get("csrf_token", ""),
                    csrf_header=kw.get("csrf_header", "X-XSRF-TOKEN"),
                    http_transport=fake_transport,
                    page_delay_s=0.0,
                    file_delay_s=0.0,
                    row_delay_s=0.0,
                ),
            )

            api = TaxCapDesktopApi(
                db=db,
                license_manager=lic,  # type: ignore[arg-type]
                auth_manager=auth,
                hoso_pipeline=pipeline,
            )

            # 1. Chạy hàng đợi Multi-MST cho cổng DVC (0101234567 có phiên RAM -> done, 0309876543-001 chưa mật khẩu -> attention)
            snap = api.queue.run_sync(
                ["0101234567", "0309876543-001"],
                portal="dvc",
                options={
                    "source": "dvc",
                    "fromDate": "2025-07-01",
                    "toDate": "2025-12-31",
                    "kinds": ["hoso", "thongbao"],
                    "acceptedOnly": True,
                },
            )
            self.assertEqual(snap["summary"]["done"], 1)
            self.assertEqual(snap["summary"]["attention"], 1)

            # 2. Kiểm tra cây thư mục & tên tệp chuẩn: HoSoThue/<TenCongTy>/DVC/<maGiaoDich>_<HoSo|ThongBao>[_n].<ext>
            # Trong 3 dòng DVC: dòng 2 bị "Không chấp nhận" nên bị lọc bởi acceptedOnly=True -> còn 2 hồ sơ × (1 HoSo + 2 ThongBao) = 6 file
            done_item = next(it for it in snap["items"] if it["mst"] == "0101234567")
            self.assertEqual(done_item["processedCount"], 6)
            out_dir = Path(done_item["extra"]["outputDir"])
            self.assertTrue(out_dir.is_dir())
            self.assertEqual(out_dir.name, "DVC")
            self.assertEqual(out_dir.parent.parent.name, "HoSoThue")

            expected_files = {
                "HS2025072401_HoSo.xml",
                "HS2025072401_ThongBao_1.pdf",
                "HS2025072401_ThongBao_2.pdf",
                "HS2025102103_HoSo.xml",
                "HS2025102103_ThongBao_1.pdf",
                "HS2025102103_ThongBao_2.pdf",
            }
            actual_files = {p.name for p in out_dir.iterdir() if p.is_file()}
            self.assertEqual(actual_files, expected_files)
            # Không bao giờ sinh file Excel trong HoSoThue
            self.assertFalse(any(p.suffix.lower() == ".xlsx" for p in out_dir.rglob("*")))

            # 3. Kiểm tra SQLite hoso_cache đã lưu và ghi nhận lượt dùng bản quyền
            cached = api.list_cached_hoso("0101234567", "dvc")["rows"]
            self.assertEqual(len(cached), 3)
            self.assertIn(("hoso", 1), lic.recorded)

            # 4. Kiểm tra tra cứu & tải nguồn Thuế điện tử (TĐT -> thư mục ThueDienTu) qua IPC trực tiếp
            sr_tdt = api.search_hoso(
                "0101234567",
                {"source": "tdt", "fromDate": "2025-01-01", "toDate": "2025-06-30"},
            )
            self.assertTrue(sr_tdt["ok"])
            self.assertEqual(len(sr_tdt["rows"]), 1)
            dl_tdt = api.download_hoso_rows(
                "0101234567",
                {"source": "tdt", "ids": ["MHS_TDT_01"], "kinds": ["hoso", "thongbao"]},
            )
            self.assertTrue(dl_tdt["ok"])
            tdt_dir = Path(dl_tdt["outputDir"])
            self.assertEqual(tdt_dir.name, "ThueDienTu")
            self.assertTrue((tdt_dir / "1102025041891204_HoSo.xml").is_file())
            self.assertTrue((tdt_dir / "1102025041891204_ThongBao_1.pdf").is_file())
            self.assertTrue((tdt_dir / "1102025041891204_ThongBao_2.pdf").is_file())

            # 5. Kiểm tra chặn khi MST vượt giới hạn bản quyền
            auth.set_manual_session("0309876543-001", dvc_cookie="JSESSIONID=other_mst")
            blocked = api.search_hoso(
                "0309876543-001",
                {"source": "dvc", "fromDate": "2025-07-01", "toDate": "2025-12-31"},
            )
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["code"], "MST_LIMIT")


if __name__ == "__main__":
    unittest.main()
