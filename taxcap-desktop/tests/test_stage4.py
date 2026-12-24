"""Bộ kiểm thử đơn vị & tích hợp cho Chặng 4:
- API HĐĐT chống 403/429, cắt tháng/10 ngày, chế độ patient & ngắt stop_event tức thì
- Giải nén ZIP an toàn (chống Zip Slip), giữ nguyên byte XML gốc & tự cache ảnh nền Trống đồng
- Chặn XXE, sắp xếp kế toán 4 tầng, định khoản 1111/331, soi lệch JSON vs XML & rủi ro 3 màu
- Đồng bộ thông minh 2 bước trên SQLite (`invoices_cache`) + cache BHP 24h (`bhp_cache`)
- Dựng HTML Trống đồng (có mã & không mã `ttxly=6`), Worker Pool CDP Edge & gộp PDF Bookmarks/Duplex
- Xuất Excel kế toán chuyên sâu lên tới 11 sheet (DN & HKD)
- Chạy trọn gói `HddtCompanyPipeline` bên trong `MultiMstQueueRunner`
"""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.auth.auth_manager import AuthManager
from core.hddt.client import (
    HddtApiClient,
    HddtApiError,
    HttpResponseData,
    normalize_invoice_key,
    safe_extract_invoice_zip,
    split_days,
    split_months,
)
from core.hddt.excel_exporter import build_excel_filename, build_sheets, export_hddt_workbook
from core.hddt.pdf_engine import (
    EdgeCdpPdfPool,
    _minimal_fallback_pdf_bytes,
    merge_pdfs_for_bookkeeping,
    money_words_vi,
    prepare_invoice_html,
)
from core.hddt.pipeline import HddtCompanyPipeline, build_invoice_base_filename
from core.hddt.xml_risk import (
    evaluate_invoice_risk,
    get_purchase_account_map,
    parse_invoice_xml,
    plan_two_step_sync,
    sort_invoices,
)
from core.queue.multi_mst import MultiMstQueueRunner
from core.storage.database import TaxCapDatabase


def _sample_xml_bytes(
    *,
    nbmst: str = "0109998887",
    nbten: str = "CÔNG TY TNHH VẬT TƯ ALPHA",
    nmmst: str = "0101234567",
    nmten: str = "CÔNG TY TNHH AN PHÁT",
    khmshdon: str = "1",
    khhdon: str = "C26TAA",
    shdon: str = "0000123",
    nlap: str = "2026-01-15",
    cthue: int = 10_000_000,
    thue: int = 800_000,
    tong: int = 10_800_000,
    httt: str = "CK",
    with_signature: bool = True,
    with_bom: bool = False,
) -> bytes:
    cert_payload = base64.b64encode(f"CN={nbten}, MST:{nbmst}".encode("utf-8")).decode("ascii")
    sig_block = (
        f"""
        <DSCKS>
          <NBan>
            <Signature>
              <KeyInfo><X509Data><X509Certificate>{cert_payload}</X509Certificate></X509Data></KeyInfo>
              <SigningTime>{nlap}T09:15:00Z</SigningTime>
            </Signature>
          </NBan>
          <CQT><Signature><DigestValue>OK</DigestValue></Signature></CQT>
        </DSCKS>
        """
        if with_signature
        else "<DSCKS/>"
    )
    xml_str = f"""<?xml version="1.0" encoding="UTF-8"?>
<HDon>
  <DLHDon>
    <TTChung>
      <KHMSHDon>{khmshdon}</KHMSHDon>
      <KHHDon>{khhdon}</KHHDon>
      <SHDon>{shdon}</SHDon>
      <NLap>{nlap}</NLap>
      <DVTTe>VND</DVTTe>
      <TGia>1</TGia>
      <HTTToan>{httt}</HTTToan>
      <TTKhac>
        <TTin><TTruong>MaTraCuu</TTruong><DLieu>MISA-ABC-999</DLieu></TTin>
        <TTin><TTruong>LinkTraCuu</TTruong><DLieu>https://www.meinvoice.vn/tra-cuu/</DLieu></TTin>
      </TTKhac>
    </TTChung>
    <NDHDon>
      <NBan><Ten>{nbten}</Ten><MST>{nbmst}</MST><DChi>123 Nguyễn Trãi, Hà Nội</DChi></NBan>
      <NMua><Ten>{nmten}</Ten><MST>{nmmst}</MST><DChi>456 Cầu Giấy, Hà Nội</DChi></NMua>
      <DSHHDVu>
        <HHDVu>
          <TChat>1</TChat><MHHDVu>SP01</MHHDVu><THHDVu>Thép hộp mạ kẽm 40x80</THHDVu>
          <DVTinh>Cây</DVTinh><SLuong>10</SLuong><DGia>600000</DGia><ThTien>6000000</ThTien><TSuat>8%</TSuat><TThue>480000</TThue>
        </HHDVu>
        <HHDVu>
          <TChat>1</TChat><MHHDVu>SP02</MHHDVu><THHDVu>Phụ kiện bản lề inox</THHDVu>
          <DVTinh>Bộ</DVTinh><SLuong>20</SLuong><DGia>250000</DGia><ThTien>5000000</ThTien><TSuat>8%</TSuat><TThue>400000</TThue>
        </HHDVu>
        <HHDVu>
          <TChat>3</TChat><MHHDVu>CK01</MHHDVu><THHDVu>Chiết khấu thương mại đơn hàng</THHDVu>
          <DVTinh></DVTinh><SLuong>1</SLuong><DGia>1000000</DGia><ThTien>1000000</ThTien><TSuat>8%</TSuat><TThue>80000</TThue>
        </HHDVu>
      </DSHHDVu>
      <TToan>
        <TgTCThue>{cthue}</TgTCThue>
        <TgTThue>{thue}</TgTThue>
        <TgTTTBSo>{tong}</TgTTTBSo>
        <TgTTTBChu>Mười triệu tám trăm nghìn đồng chẵn</TgTTTBChu>
      </TToan>
    </NDHDon>
  </DLHDon>
  {sig_block}
</HDon>"""
    raw = xml_str.encode("utf-8")
    return (b"\xef\xbb\xbf" + raw) if with_bom else raw


def _make_invoice_zip(xml_bytes: bytes, *, include_bg: bool = True, malicious_entry: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("invoice.xml", xml_bytes)
        zf.writestr(
            "invoice.html",
            "<html><head><title>HĐ</title></head><body style=\"background:url('viewinvoice-bg.jpg')\"><img src='sign-check.jpg'/><h1>HĐĐT</h1></body></html>",
        )
        if include_bg:
            zf.writestr("viewinvoice-bg.jpg", b"\xff\xd8\xff\xe0FAKE_BRONZE_DRUM_JPG")
            zf.writestr("sign-check.jpg", b"\xff\xd8\xff\xe0FAKE_SIGN_CHECK_JPG")
        if malicious_entry:
            zf.writestr(malicious_entry, b"evil")
    return buf.getvalue()


class TestStage4HddtEngine(unittest.TestCase):
    def test_date_chunking_headers_429_and_patient_stop(self) -> None:
        # 1. Cắt tháng & cắt 10 ngày chính xác
        months = split_months("2026-01-15", "2026-03-10")
        self.assertEqual(
            months,
            [("15/01/2026", "31/01/2026"), ("01/02/2026", "28/02/2026"), ("01/03/2026", "10/03/2026")],
        )
        days = split_days("2026-01-01", "2026-01-25", 10)
        self.assertEqual(
            days,
            [("01/01/2026", "10/01/2026"), ("11/01/2026", "20/01/2026"), ("21/01/2026", "25/01/2026")],
        )

        # 2. Kiểm tra đủ bộ header chống 403 + tự phục hồi 429 + HTML-on-200 + patient=True
        captured_headers: list[dict[str, str]] = []
        sleeps: list[float] = []
        call_count = {"n": 0}

        def fake_transport(_method: str, _url: str, headers: dict[str, str], _timeout: float) -> HttpResponseData:
            captured_headers.append(headers)
            call_count["n"] += 1
            if call_count["n"] == 1:
                return HttpResponseData(429, {"retry-after": "7"}, b"Too Many Requests")
            if call_count["n"] == 2:
                return HttpResponseData(200, {"content-type": "text/html"}, b"<html>Bao tri</html>")
            if call_count["n"] == 3:
                return HttpResponseData(500, {"content-type": "application/json"}, b'{"message":"busy"}')
            return HttpResponseData(200, {"content-type": "application/json"}, b'{"ok":true,"shdon":"123"}')

        client = HddtApiClient(
            token="Bearer header.payload.sig",
            http_transport=fake_transport,
            sleep_fn=lambda s, _ev: (sleeps.append(s) or False),
            min_gap_sec=0.0,
        )
        data = client.request_raw("/query/invoices/detail?shdon=123", action="Xem chi tiết", patient=True)
        self.assertEqual(data["shdon"], "123")
        self.assertEqual(call_count["n"], 4)
        self.assertIn(7.0, sleeps)  # Tuân thủ Retry-After của 429

        h0 = captured_headers[0]
        self.assertEqual(h0["Authorization"], "Bearer header.payload.sig")
        self.assertEqual(h0["Accept-Language"], "vi")
        self.assertEqual(h0["End-Point"], "/tra-cuu/tra-cuu-hoa-don")
        self.assertTrue(len(h0["request-id"]) >= 32)
        self.assertTrue(bool(h0["Action"]))

        # 3. Ngắt tức thì bằng stop_event trong chế độ patient=True
        stop_ev = threading.Event()
        stop_ev.set()
        with self.assertRaises(HddtApiError) as ctx:
            client.request_raw("/query/invoices/detail?shdon=999", patient=True, stop_event=stop_ev)
        self.assertEqual(ctx.exception.code, "stopped")

    def test_safe_zip_extraction_zip_slip_and_bronze_drum_asset_caching(self) -> None:
        raw_xml_with_bom = _sample_xml_bytes(with_bom=True)
        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp) / "assets"

            # Chặn Zip Slip `../evil.txt`
            bad_zip = _make_invoice_zip(raw_xml_with_bom, malicious_entry="../evil.txt")
            with self.assertRaises(ValueError):
                safe_extract_invoice_zip(bad_zip, assets_dir=assets_dir)

            # Gói ZIP hợp lệ: giữ NGUYÊN từng byte XML gốc (kể cả BOM) + tự lưu 2 ảnh Trống đồng
            good_zip = _make_invoice_zip(raw_xml_with_bom, include_bg=True)
            extracted = safe_extract_invoice_zip(good_zip, assets_dir=assets_dir)
            self.assertEqual(extracted["xml_bytes"], raw_xml_with_bom)
            self.assertIn("viewinvoice-bg.jpg", extracted["cached_assets"])
            self.assertIn("sign-check.jpg", extracted["cached_assets"])
            self.assertTrue((assets_dir / "viewinvoice-bg.jpg").is_file())
            self.assertTrue((assets_dir / "sign-check.jpg").is_file())

    def test_xxe_blocking_xml_cross_check_risk_3_colors_and_4_level_sort(self) -> None:
        # 1. Chặn tuyệt đối XXE
        xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><HDon>&xxe;</HDon>'
        with self.assertRaises(ValueError):
            parse_invoice_xml(xxe_xml)

        # 2. Sắp xếp 4 tầng: UTC+7 (2026-09-29T17:00:00Z = 30/09 VN), mua vào trước bán ra, 4 số cuối tăng dần
        rows_unsorted = [
            {"id": "s1", "kind": "sold", "tdlap": "2026-09-29T17:00:00Z", "shdon": "0001", "khhdon": "C26TAA", "khmshdon": "1"},
            {"id": "p2", "kind": "purchase", "tdlap": "2026-09-30T02:00:00Z", "shdon": "1400", "khhdon": "C26TAA", "khmshdon": "1"},
            {"id": "p1", "kind": "purchase", "tdlap": "2026-09-29T17:00:00Z", "shdon": "6751346", "khhdon": "C26TAA", "khmshdon": "1"},
            {"id": "p0", "kind": "purchase", "tdlap": "2026-09-28T10:00:00Z", "shdon": "9999", "khhdon": "C26TAA", "khmshdon": "1"},
        ]
        ordered_ids = [r["id"] for r in sort_invoices(rows_unsorted)]
        self.assertEqual(ordered_ids, ["p0", "p1", "p2", "s1"])

        # 3. Định khoản 1111 vs 331 (2 hóa đơn cùng NCC cùng ngày 3tr + 3tr = 6tr >= 5tr -> cả 2 đều 331!)
        p_rows = [
            {"_key": "a", "kind": "purchase", "tdlap": "2026-01-15T03:00:00Z", "nbmst": "0109998887", "tgtttbso": 3_000_000, "tthai": 1},
            {"_key": "b", "kind": "purchase", "tdlap": "2026-01-15T08:00:00Z", "nbmst": "0109998887", "tgtttbso": 3_000_000, "tthai": 1},
            {"_key": "c", "kind": "purchase", "tdlap": "2026-01-15T09:00:00Z", "nbmst": "0107776665", "tgtttbso": 2_000_000, "tthai": 1},
            {"_key": "d", "kind": "purchase", "tdlap": "2026-01-15T10:00:00Z", "nbmst": "0107776665", "tgtttbso": 9_000_000, "tthai": 6},  # Đã hủy không cộng dồn
        ]
        acc_map = get_purchase_account_map(p_rows)
        self.assertEqual(acc_map["a"], "331")
        self.assertEqual(acc_map["b"], "331")
        self.assertEqual(acc_map["c"], "1111")

        # 4. Đánh giá rủi ro 3 màu + soi lệch chéo JSON vs XML gốc
        xml_detail = parse_invoice_xml(_sample_xml_bytes(cthue=10_000_000, thue=800_000, tong=10_800_000))
        clean_row = {
            "kind": "purchase",
            "form": "hddt",
            "tthai": 1,
            "tdlap": "2026-01-15T03:00:00Z",
            "nbmst": "0109998887",
            "nbten": "CÔNG TY TNHH VẬT TƯ ALPHA",
            "nmmst": "0101234567",
            "nmten": "CÔNG TY TNHH AN PHÁT",
            "tgtcthue": 10_000_000,
            "tgtthue": 800_000,
            "tgtttbso": 10_800_000,
            "httt": "CK",
            "dvtte": "VND",
            "rates": [{"tsuat": "8%", "thtien": 10_000_000, "tthue": 800_000}],
        }
        r_green = evaluate_invoice_risk(
            clean_row,
            xml_detail,
            company_mst="0101234567",
            company_name="CÔNG TY TNHH AN PHÁT",
            illegal_hits={},
        )
        self.assertEqual(r_green["riskLevel"], "green")
        self.assertFalse(r_green["xmlMismatch"])

        # Lệch tổng tiền giữa JSON (10.900.000) và XML (10.800.000) -> tự đánh cờ Đỏ!
        mismatch_row = dict(clean_row, tgtttbso=10_900_000)
        r_red = evaluate_invoice_risk(
            mismatch_row,
            xml_detail,
            company_mst="0101234567",
            company_name="CÔNG TY TNHH AN PHÁT",
            illegal_hits={},
        )
        self.assertEqual(r_red["riskLevel"], "red")
        self.assertTrue(r_red["xmlMismatch"])
        self.assertTrue(any("JSON vs XML" in note for note in r_red["notes"]))

        # Hóa đơn tiền mặt >= 5tr sau 01/07/2025 -> Đỏ; TM/CK hỗn hợp -> Vàng
        tm_ck_row = dict(clean_row, httt="TM/CK")
        xml_tm_ck = parse_invoice_xml(_sample_xml_bytes(httt="TM/CK"))
        r_yellow = evaluate_invoice_risk(
            tm_ck_row,
            xml_tm_ck,
            company_mst="0101234567",
            company_name="CÔNG TY TNHH AN PHÁT",
            illegal_hits={},
        )
        self.assertEqual(r_yellow["riskLevel"], "yellow")

        # MST nằm trong danh sách BHP -> Đỏ
        r_bhp = evaluate_invoice_risk(
            clean_row,
            xml_detail,
            company_mst="0101234567",
            company_name="CÔNG TY TNHH AN PHÁT",
            illegal_hits={"0109998887": {"mst": "0109998887", "ncnhat": "2026-01-10T00:00:00Z", "invoices": []}},
        )
        self.assertEqual(r_bhp["riskLevel"], "red")
        self.assertEqual(r_bhp["bhpLabel"], "Có tên")

    def test_two_step_sync_and_24h_bhp_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = TaxCapDatabase(Path(tmp) / "taxcap.db")
            xml_file = Path(tmp) / "inv1.xml"
            xml_file.write_bytes(_sample_xml_bytes())

            # Lần 1: lưu 2 hóa đơn vào SQLite
            db.upsert_invoices(
                [
                    {
                        "mst_cty": "0101234567",
                        "kind": "purchase",
                        "form": "hddt",
                        "invoice_id": "inv-1",
                        "tthai": 1,
                        "ttxly": 5,
                        "xml_path": str(xml_file),
                    },
                    {
                        "mst_cty": "0101234567",
                        "kind": "purchase",
                        "form": "hddt",
                        "invoice_id": "inv-2",
                        "tthai": 1,
                        "ttxly": 5,
                        "xml_path": str(xml_file),
                    },
                ]
            )

            # Lần 2: inv-1 giữ nguyên (reused), inv-2 chuyển sang Bị hủy (tthai=6 -> status_changed), inv-3 mới (new)
            cached = db.get_cached_invoice_map("0101234567")
            portal_rows = [
                {"id": "inv-1", "tthai": 1, "ttxly": 5, "khhdon": "C26TAA", "shdon": "001"},
                {"id": "inv-2", "tthai": 6, "ttxly": 5, "khhdon": "C26TAA", "shdon": "002"},
                {"id": "inv-3", "tthai": 1, "ttxly": 5, "khhdon": "C26TAA", "shdon": "003"},
            ]
            plan = plan_two_step_sync(portal_rows, cached, need_xml=True, need_pdf=False)
            self.assertEqual(plan["stats"]["reusedCount"], 1)
            self.assertEqual(plan["stats"]["downloadCount"], 2)
            self.assertEqual(plan["stats"]["statusChangedCount"], 1)
            self.assertEqual(plan["statusChangedAlerts"][0]["invoiceId"], "inv-2")

            # BHP cache 24h: lượt 1 gọi 2 API (version + batch), lượt 2 chỉ gọi version và hit cache!
            calls: list[str] = []

            def bhp_transport(_m: str, url: str, _h: dict[str, str], _t: float) -> HttpResponseData:
                calls.append(url)
                if "size=1" in url:
                    return HttpResponseData(
                        200,
                        {"content-type": "application/json"},
                        json.dumps({"total": 100, "datas": [{"id": "v1", "ncnhat": "2026-01-15"}]}).encode(),
                    )
                return HttpResponseData(
                    200,
                    {"content-type": "application/json"},
                    json.dumps({"datas": [{"mst": "0109998887", "id": "b1", "ncnhat": "2026-01-15"}]}).encode(),
                )

            client = HddtApiClient(http_transport=bhp_transport, sleep_fn=lambda _s, _e: False, min_gap_sec=0.0)
            res1 = client.check_illegal_bhp(["0109998887"], db=db)
            self.assertFalse(res1["fromCache"])
            self.assertIn("0109998887", res1["hits"])
            calls_after_first = len(calls)

            res2 = client.check_illegal_bhp(["0109998887"], db=db)
            self.assertTrue(res2["fromCache"])
            self.assertIn("0109998887", res2["hits"])
            self.assertEqual(len(calls), calls_after_first + 1)  # Chỉ check signature, không gọi lại batch MST

    def test_pdf_bronze_drum_html_cdp_pool_and_duplex_bookmark_merge(self) -> None:
        self.assertIn("Mười hai triệu ba trăm bốn mươi lăm nghìn", money_words_vi(12_345_000))

        with tempfile.TemporaryDirectory() as tmp:
            assets_dir = Path(tmp) / "assets"
            assets_dir.mkdir(parents=True)
            (assets_dir / "viewinvoice-bg.jpg").write_bytes(b"\xff\xd8\xff\xe0BG")
            (assets_dir / "sign-check.jpg").write_bytes(b"\xff\xd8\xff\xe0SIGN")

            # HTML cho HĐ không mã (`ttxly === 6`) phải có nền Trống đồng data URI + số tiền bằng chữ
            row_uncoded = {
                "kind": "purchase",
                "form": "hddt",
                "ttxly": 6,
                "khmshdon": "1",
                "khhdon": "K26TAA",
                "shdon": "0000007",
                "tdlap": "2026-01-20T03:00:00Z",
                "nbmst": "0109998887",
                "nbten": "CÔNG TY KHÔNG MÃ",
                "nmmst": "0101234567",
                "nmten": "CÔNG TY AN PHÁT",
                "tgtcthue": 5_000_000,
                "tgtthue": 500_000,
                "tgtttbso": 5_500_000,
            }
            html_fallback = prepare_invoice_html(row_uncoded, None, html_text=None, assets_dir=assets_dir)
            self.assertIn("data:image/jpeg;base64,", html_fallback)
            self.assertIn("Năm triệu năm trăm nghìn đồng", html_fallback)
            self.assertIn("HĐ không mã (ttxly=6)", html_fallback)

            # Worker Pool CDP Headless Edge với renderer giả lập xác nhận scale=0.53 & printBackground=True
            seen_opts: list[dict] = []

            def fake_cdp(html_doc: str, opts: dict) -> bytes:
                seen_opts.append(opts)
                self.assertIn("HÓA ĐƠN", html_doc)
                return _minimal_fallback_pdf_bytes("Inv", page_count=1)

            with EdgeCdpPdfPool(worker_count=2, scale_mode="fixed_53", cdp_renderer=fake_cdp) as pool:
                pdf1_bytes = pool.render_html_to_pdf(html_fallback)
            self.assertTrue(pdf1_bytes.startswith(b"%PDF-"))
            self.assertEqual(seen_opts[0]["scale"], 0.53)
            self.assertTrue(seen_opts[0]["printBackground"])

            # Gộp PDF kẹp sổ: 2 hóa đơn (1 trang lẻ + 2 trang chẵn) với insert_blank_duplex=True
            # => 1 + 1 (blank) + 2 = 4 trang, sắp xếp theo đúng 4 tầng!
            p1 = Path(tmp) / "a.pdf"
            p2 = Path(tmp) / "b.pdf"
            p1.write_bytes(_minimal_fallback_pdf_bytes("Late", page_count=2))
            p2.write_bytes(_minimal_fallback_pdf_bytes("Early", page_count=1))

            merged_out = Path(tmp) / "merged.pdf"
            res = merge_pdfs_for_bookkeeping(
                [
                    {
                        "pdf_path": p1,
                        "row": {"kind": "purchase", "tdlap": "2026-01-25T03:00:00Z", "khhdon": "C26TAA", "shdon": "0002", "nbten": "NCC B"},
                    },
                    {
                        "pdf_path": p2,
                        "row": {"kind": "purchase", "tdlap": "2026-01-10T03:00:00Z", "khhdon": "C26TAA", "shdon": "0001", "nbten": "NCC A"},
                    },
                ],
                merged_out,
                insert_blank_duplex=True,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["invoiceCount"], 2)
            self.assertEqual(res["blankPagesInserted"], 1)  # Chèn 1 trang trắng sau hóa đơn 1 trang lẻ
            self.assertEqual(res["totalPages"], 4)
            # Bookmark đầu tiên phải là hóa đơn ngày 10/01 (sắp xếp 4 tầng trước ngày 25/01)
            self.assertIn("10/01/2026", res["bookmarks"][0]["title"])
            self.assertEqual(res["bookmarks"][1]["pageIndex"], 2)  # Trang 0 (HĐ1) + Trang 1 (trắng) -> HĐ2 bắt đầu trang 2!

    def test_excel_11_sheets_for_dn_and_hdkd_for_hkd(self) -> None:
        xml_buy = parse_invoice_xml(_sample_xml_bytes(shdon="0000101", cthue=10_000_000, thue=800_000, tong=10_800_000))
        xml_sell = parse_invoice_xml(
            _sample_xml_bytes(
                nbmst="0101234567",
                nbten="CÔNG TY TNHH AN PHÁT",
                nmmst="0305556667",
                nmten="KHÁCH HÀNG BETA",
                shdon="0000055",
                cthue=20_000_000,
                thue=1_600_000,
                tong=21_600_000,
            )
        )
        row_buy = {
            "_key": "k-buy-1",
            "kind": "purchase",
            "form": "hddt",
            "tthai": 1,
            "ttxly": 5,
            "khmshdon": "1",
            "khhdon": "C26TAA",
            "shdon": "0000101",
            "tdlap": "2026-01-15T03:00:00Z",
            "nbmst": "0109998887",
            "nbten": "CÔNG TY TNHH VẬT TƯ ALPHA",
            "nmmst": "0101234567",
            "nmten": "CÔNG TY TNHH AN PHÁT",
            "tgtcthue": 10_000_000,
            "tgtthue": 800_000,
            "tgtttbso": 10_800_000,
            "dvtte": "VND",
            "httt": "CK",
            "rates": [{"tsuat": "8%", "thtien": 10_000_000, "tthue": 800_000}],
        }
        row_buy_adj = {
            "_key": "k-buy-2",
            "kind": "purchase",
            "form": "hddt",
            "tthai": 2,
            "ttxly": 5,
            "khmshdon": "1",
            "khhdon": "C26TAA",
            "shdon": "0000102",
            "tdlap": "2026-02-10T03:00:00Z",
            "nbmst": "0109998887",
            "nbten": "CÔNG TY TNHH VẬT TƯ ALPHA",
            "nmmst": "0101234567",
            "nmten": "CÔNG TY TNHH AN PHÁT",
            "tgtcthue": 2_000_000,
            "tgtthue": 160_000,
            "tgtttbso": 2_160_000,
            "dvtte": "VND",
            "httt": "TM",
            "goc": "1-C26TAA-0000101",
            "gocRef": {"nbmst": "0109998887", "khmshdon": "1", "khhdon": "C26TAA", "shdon": "0000101"},
            "rates": [{"tsuat": "8%", "thtien": 2_000_000, "tthue": 160_000}],
        }
        row_sell = {
            "_key": "k-sell-1",
            "kind": "sold",
            "form": "hddt",
            "tthai": 1,
            "ttxly": 5,
            "khmshdon": "1",
            "khhdon": "C26TBB",
            "shdon": "0000055",
            "tdlap": "2026-03-05T03:00:00Z",
            "nbmst": "0101234567",
            "nbten": "CÔNG TY TNHH AN PHÁT",
            "nmmst": "0305556667",
            "nmten": "KHÁCH HÀNG BETA",
            "tgtcthue": 20_000_000,
            "tgtthue": 1_600_000,
            "tgtttbso": 21_600_000,
            "dvtte": "VND",
            "httt": "CK",
            "rates": [{"tsuat": "8%", "thtien": 20_000_000, "tthue": 1_600_000}],
        }
        rows = [row_buy, row_buy_adj, row_sell]
        details = {"k-buy-1": xml_buy, "k-buy-2": xml_buy, "k-sell-1": xml_sell}

        # Kiểm tra DN trọn Quý 1 (01/01/2026 -> 31/03/2026) -> đủ 10 sheet DN (và 11 sheet khi bật cả hdkd + gtgt)
        built_all11 = build_sheets(
            rows,
            details,
            {
                "tuNgay": "01/01/2026",
                "denNgay": "31/03/2026",
                "mst": "0101234567",
                "company": "CÔNG TY TNHH AN PHÁT",
                "entityType": "DN",
                "kinds": ["purchase", "sold"],
                "withLines": True,
                "sheets": {"hdkd": True, "gtgt": True},
                "illegal": {},
            },
        )
        names_11 = [s["name"] for s in built_all11["sheets"]]
        self.assertEqual(len(names_11), 11)
        self.assertEqual(
            names_11,
            [
                "DS hóa đơn",
                "DS HĐ mua vào",
                "DS HĐ bán ra",
                "Chi tiết sản phẩm",
                "Chi tiết SP mua vào",
                "Chi tiết SP bán ra",
                "Kiểm tra rủi ro HĐ",
                "HĐ thay thế, điều chỉnh",
                "Phụ lục giảm thuế GTGT",
                "Bảng kê HĐKD (01-2)",
                "Tờ khai 01GTGT (tham khảo)",
            ],
        )

        # Kiểm tra quy tắc gộp dòng Chi tiết SP mua vào (dòng 1 có STT + Tài khoản có '331'; dòng 2 trống các cột đầu!)
        sp_buy = next(s for s in built_all11["sheets"] if s["name"] == "Chi tiết SP mua vào")
        self.assertEqual(sp_buy["rows"][0][0], 1)  # STT = 1
        self.assertEqual(sp_buy["rows"][0][2], "331")  # Tài khoản có = 331 (>= 5tr)
        self.assertEqual(sp_buy["rows"][1][0], "")  # Dòng 2 cùng HĐ để trống STT
        self.assertEqual(sp_buy["rows"][1][2], "")  # Dòng 2 cùng HĐ để trống Tài khoản có
        self.assertEqual(sp_buy["rows"][1][11], "Phụ kiện bản lề inox")

        # Kiểm tra Phụ lục giảm thuế GTGT ẩn chính xác 22 dòng đầu (index 0..21)
        pl_sheet = next(s for s in built_all11["sheets"] if s["name"] == "Phụ lục giảm thuế GTGT")
        for r_i in range(22):
            self.assertTrue(pl_sheet["rowProps"][r_i]["hidden"])

        # Xuất ra tệp .xlsx thật và kiểm tra cấu trúc ZIP OpenXML hợp lệ + tên file chuẩn
        with tempfile.TemporaryDirectory() as tmp:
            fname = build_excel_filename("0101234567", "2026-01-01", "2026-03-31", kinds=["purchase", "sold"], with_lines=True)
            self.assertEqual(fname, "0101234567_BangKeChiTiet_MuaVao-BanRa_2026-01-01_2026-03-31.xlsx")
            xlsx_path = Path(tmp) / fname
            export_res = export_hddt_workbook(
                rows,
                details,
                xlsx_path,
                opts={
                    "tuNgay": "01/01/2026",
                    "denNgay": "31/03/2026",
                    "mst": "0101234567",
                    "company": "CÔNG TY TNHH AN PHÁT",
                    "entityType": "DN",
                    "kinds": ["purchase", "sold"],
                    "withLines": True,
                    "illegal": {},
                },
            )
            self.assertTrue(export_res["ok"])
            self.assertTrue(xlsx_path.is_file())
            with zipfile.ZipFile(xlsx_path, "r") as zf:
                wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
                self.assertIn("DS HĐ mua vào", wb_xml)
                self.assertIn("Tờ khai 01GTGT (tham khảo)", wb_xml)

    def test_full_hddt_pipeline_inside_multi_mst_queue_and_second_run_reuse(self) -> None:
        raw_xml = _sample_xml_bytes(shdon="0000888", with_bom=True)
        zip_bytes = _make_invoice_zip(raw_xml, include_bg=True)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = TaxCapDatabase(tmp_path / "taxcap.db")
            assets_dir = tmp_path / "assets"
            out_root = tmp_path / "Output"
            db.save_settings({"outputDir": str(out_root)})
            db.upsert_company(
                {
                    "mst": "0101234567",
                    "name": "Công ty TNHH An Phát",
                    "entityType": "DN",
                    "hddtUsername": "0101234567",
                }
            )

            auth = AuthManager(db)
            hdr = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode("ascii").rstrip("=")
            pld = (
                base64.urlsafe_b64encode(json.dumps({"sub": "0101234567", "exp": 4_102_444_800}).encode("utf-8"))
                .decode("ascii")
                .rstrip("=")
            )
            set_res = auth.set_manual_session("0101234567", hddt_jwt=f"{hdr}.{pld}.sig")
            self.assertTrue(set_res["ok"])

            export_xml_calls = {"count": 0}

            def mock_transport(_m: str, url: str, _h: dict[str, str], _t: float) -> HttpResponseData:
                if "/query/invoices/purchase" in url:
                    payload = {
                        "datas": [
                            {
                                "id": "inv-888",
                                "nbmst": "0109998887",
                                "nbten": "CÔNG TY TNHH VẬT TƯ ALPHA",
                                "nmmst": "0101234567",
                                "nmten": "CÔNG TY TNHH AN PHÁT",
                                "khmshdon": "1",
                                "khhdon": "C26TAA",
                                "shdon": "0000888",
                                "tdlap": "2026-01-15T03:00:00Z",
                                "tgtcthue": 10_000_000,
                                "tgtthue": 800_000,
                                "tgtttbso": 10_800_000,
                                "dvtte": "VND",
                                "tthai": 1,
                                "ttxly": 5,
                                "httt": "CK",
                            }
                        ],
                        "state": "",
                    }
                    return HttpResponseData(200, {"content-type": "application/json"}, json.dumps(payload).encode())
                if "/export-xml" in url:
                    export_xml_calls["count"] += 1
                    return HttpResponseData(200, {"content-type": "application/zip"}, zip_bytes)
                if "/nbhdbhp/guest" in url:
                    return HttpResponseData(200, {"content-type": "application/json"}, b'{"total":0,"datas":[]}')
                return HttpResponseData(200, {"content-type": "application/json"}, b"{}")

            pipeline = HddtCompanyPipeline(
                db,
                auth_manager=auth,
                assets_dir=assets_dir,
                client_factory=lambda token, assets_dir: HddtApiClient(
                    token=token,
                    http_transport=mock_transport,
                    sleep_fn=lambda _s, _e: False,
                    min_gap_sec=0.0,
                    assets_dir=assets_dir,
                ),
                cdp_renderer=lambda _html, _opts: _minimal_fallback_pdf_bytes("Inv888", page_count=1),
            )
            runner = MultiMstQueueRunner(db, auth, company_task_handler=pipeline.run_for_company)

            run_opts = {
                "fromDate": "2026-01-01",
                "toDate": "2026-01-31",
                "kind": "purchase",
                "form": "hddt",
                "exportExcel": True,
                "exportXml": True,
                "exportHtml": True,
                "exportPdf": True,
                "mergePdf": True,
                "pdfScaleMode": "fixed_53",
                "pdfInsertBlankDuplex": True,
            }

            # Lần chạy 1: tải mới 1 HĐ, tạo đủ XML (giữ nguyên BOM), HTML, PDF, PDF gộp & Excel
            snap1 = runner.run_sync(["0101234567"], portal="hddt", options=run_opts)
            item1 = snap1["items"][0]
            self.assertEqual(item1["status"], "done")
            self.assertEqual(item1["extra"]["downloadedCount"], 1)
            self.assertEqual(item1["extra"]["reusedCount"], 0)
            self.assertEqual(export_xml_calls["count"], 1)

            run_dir = Path(item1["extra"]["outputDir"])
            base_name = build_invoice_base_filename(
                {"kind": "purchase", "nbmst": "0109998887", "khmshdon": "1", "khhdon": "C26TAA", "shdon": "0000888"}
            )
            xml_saved = run_dir / "XML" / f"{base_name}.xml"
            html_saved = run_dir / "HTML" / base_name / "invoice.html"
            pdf_saved = run_dir / "PDF" / f"{base_name}.pdf"
            self.assertEqual(xml_saved.read_bytes(), raw_xml)  # Nguyên byte XML gốc (có BOM)
            self.assertTrue(html_saved.is_file())
            self.assertTrue(pdf_saved.is_file())
            self.assertTrue(Path(item1["extra"]["mergedPdfPath"]).is_file())
            self.assertTrue(Path(item1["extra"]["excelPath"]).is_file())
            self.assertTrue((assets_dir / "viewinvoice-bg.jpg").is_file())

            # Lần chạy 2 cùng kỳ: Đồng bộ 2 bước tái sử dụng 100%, KHÔNG gọi lại /export-xml!
            snap2 = runner.run_sync(["0101234567"], portal="hddt", options=run_opts)
            item2 = snap2["items"][0]
            self.assertEqual(item2["status"], "done")
            self.assertEqual(item2["extra"]["downloadedCount"], 0)
            self.assertEqual(item2["extra"]["reusedCount"], 1)
            self.assertEqual(export_xml_calls["count"], 1)  # Không tăng số lượt tải XML!


if __name__ == "__main__":
    unittest.main()
