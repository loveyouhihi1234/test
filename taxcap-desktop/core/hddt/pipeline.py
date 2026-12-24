"""Pipeline xử lý trọn gói Hóa đơn điện tử (HĐĐT) cho từng công ty trong hàng đợi Multi-MST.

Luồng thực thi chuẩn 6 bước:
1. Kéo danh sách hóa đơn theo kỳ chọn (`query` cắt tháng / `sco-query` cắt 10 ngày + giải SVG Captcha).
2. Đồng bộ thông minh 2 bước với SQLite `invoices_cache`:
   - Bỏ qua tải lại các hóa đơn không đổi `tthai`/`ttxly` và còn tệp đĩa nguyên vẹn.
   - Tải mới hoặc tải lại các hóa đơn đổi trạng thái (phát hiện ngay HĐ bị Hủy/Thay thế/Điều chỉnh!).
3. Lưu tệp đĩa theo đúng chuẩn thư mục nghiệp vụ:
   `HoaDon/<MST – Tên công ty>/<tuNgay>_<denNgay>/XML|HTML|PDF/[MayTinhTien/]<partnerMst|KhachLe>_<khmshdon><khhdon>_<shdon>.<ext>`
   (giữ nguyên từng byte `invoice.xml` gốc cho iTaxViewer, tự cache `viewinvoice-bg.jpg` + `sign-check.jpg` vào `assets/`).
4. Kiểm tra danh sách doanh nghiệp rủi ro BHP (cache 24h trong SQLite `bhp_cache`) + chạy bộ soi lệch XML vs JSON & rủi ro 3 màu.
5. In PDF Trống đồng qua Worker Pool CDP Headless Edge (`fixed_53` hoặc `auto_fit`) + gộp PDF kẹp sổ chuẩn 4 tầng (Bookmarks + Duplex).
6. Xuất tệp Excel kế toán chuyên sâu tối đa 11 sheet (`<MST>_<BangKeChiTiet|BangKe>_<MuaVao|BanRa>_<tuNgay>_<denNgay>.xlsx`),
   cập nhật SQLite và ghi nhận lượt dùng bản quyền (`license.record_usage("hddt", 1)`).
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Callable

from core.config import get_assets_dir
from core.hddt.client import HddtApiClient, HddtApiError, normalize_invoice_key
from core.hddt.excel_exporter import build_excel_filename, export_hddt_workbook
from core.hddt.pdf_engine import (
    CdpRenderFn,
    EdgeCdpPdfPool,
    merge_pdfs_for_bookkeeping,
    prepare_invoice_html,
)
from core.hddt.xml_risk import (
    evaluate_invoice_risk,
    parse_detail_json,
    parse_invoice_xml,
    plan_two_step_sync,
    sort_invoices,
)
from core.storage.database import TaxCapDatabase

_INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sanitize_path_segment(name: str, fallback: str = "KhongTen", max_len: int = 80) -> str:
    cleaned = _INVALID_FS_CHARS.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len].strip(" .") or fallback)


def build_invoice_base_filename(row: dict[str, Any]) -> str:
    """Quy tắc đặt tên file hóa đơn chuẩn: `<MST_doi_tac hoặc KhachLe>_<khmshdon><khhdon>_<shdon>`."""
    kind = str(row.get("kind") or "purchase")
    partner_mst = str(row.get("nbmst") if kind == "purchase" else row.get("nmmst") or "").strip()
    partner_tag = sanitize_path_segment(partner_mst, fallback="KhachLe", max_len=24) if partner_mst else "KhachLe"
    khm = sanitize_path_segment(str(row.get("khmshdon") or ""), fallback="0", max_len=8)
    khh = sanitize_path_segment(str(row.get("khhdon") or ""), fallback="HD", max_len=16)
    sh = sanitize_path_segment(str(row.get("shdon") or ""), fallback="0", max_len=16)
    return f"{partner_tag}_{khm}{khh}_{sh}"


class HddtCompanyPipeline:
    """Bộ chạy nghiệp vụ HĐĐT hoàn chỉnh cho 1 MST — cắm trực tiếp vào `MultiMstQueueRunner`."""

    def __init__(
        self,
        db: TaxCapDatabase,
        *,
        auth_manager: Any = None,
        license_manager: Any = None,
        emit_event: Callable[[str, dict[str, Any]], None] | None = None,
        client_factory: Callable[..., HddtApiClient] | None = None,
        cdp_renderer: CdpRenderFn | None = None,
        assets_dir: Path | None = None,
    ) -> None:
        self.db = db
        self.auth = auth_manager
        self.license = license_manager
        self._emit = emit_event or (lambda _evt, _payload: None)
        self._client_factory = client_factory
        self._cdp_renderer = cdp_renderer
        self._assets_dir = Path(assets_dir) if assets_dir is not None else get_assets_dir()

    def _make_client(self, token: str) -> HddtApiClient:
        if self._client_factory is not None:
            return self._client_factory(token=token, assets_dir=self._assets_dir)
        return HddtApiClient(
            token=token,
            assets_dir=self._assets_dir,
            on_log=lambda msg: self._emit("hddt_log", {"message": msg}),
        )

    def run_for_company(
        self,
        company: dict[str, Any],
        session: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
    ) -> dict[str, Any]:
        """Thực thi trọn gói tải HĐĐT, đối chiếu XML/BHP, in PDF Trống đồng và xuất Excel 11 sheet cho 1 MST."""
        mst = str(company.get("mst") or "").strip()
        company_name = str(company.get("name") or mst).strip()
        entity_type = str(company.get("entityType") or "DN").upper()
        token = str(session.get("jwt") or session.get("jwt_token") or "").strip()
        if not token and self.auth is not None and hasattr(self.auth, "sessions"):
            live_sess = self.auth.sessions.get_session(mst, "hddt")
            if live_sess is not None:
                token = str(
                    getattr(live_sess, "jwt_token", "")
                    or (getattr(live_sess, "cookies", {}) or {}).get("jwt", "")
                    or ""
                ).strip()
        if not token:
            return {
                "ok": False,
                "code": "missing_jwt",
                "requiresWebview": True,
                "message": "Chưa có phiên JWT HĐĐT hợp lệ cho công ty này.",
            }

        if mst and self.license is not None and hasattr(self.license, "check_mst_allowed"):
            lic_check = self.license.check_mst_allowed(mst, feature="hddt")
            if isinstance(lic_check, dict) and not lic_check.get("ok", True):
                return {
                    "ok": False,
                    "code": str(lic_check.get("reason") or "MST_LIMIT"),
                    "requiresWebview": False,
                    "message": str(
                        lic_check.get("message")
                        or f"Mã kích hoạt không cho phép chạy MST {mst}."
                    ),
                }

        settings = self.db.get_settings()
        root_out = Path(str(options.get("outputDir") or settings.get("outputDir") or Path.home() / "Documents" / "TaxCapDesktop"))
        from_date = str(options.get("fromDate") or "").strip()
        to_date = str(options.get("toDate") or "").strip()
        if not from_date or not to_date:
            return {"ok": False, "code": "invalid_dates", "message": "Thiếu khoảng ngày Từ ngày / Đến ngày."}

        # Hỗ trợ truyền 1 kind ('purchase'|'sale'|'sold') hoặc danh sách kinds (['purchase', 'sold'])
        raw_kinds = options.get("kinds")
        if isinstance(raw_kinds, list) and raw_kinds:
            kinds = ["sold" if k in ("sold", "sale") else "purchase" for k in raw_kinds]
        else:
            single_k = str(options.get("kind") or "purchase")
            kinds = ["sold" if single_k in ("sold", "sale") else "purchase"]

        raw_forms = options.get("forms")
        if isinstance(raw_forms, list) and raw_forms:
            forms = ["pos" if f in ("pos", "mtt", "sco-query") else "hddt" for f in raw_forms]
        else:
            single_f = str(options.get("form") or "hddt")
            forms = ["pos" if single_f in ("pos", "mtt", "sco-query") else "hddt"]

        adj_only = bool(options.get("adjOnly", False))
        export_excel = bool(options.get("exportExcel", True))
        export_xml = bool(options.get("exportXml", True))
        export_html = bool(options.get("exportHtml", False))
        export_pdf = bool(options.get("exportPdf", True))
        merge_pdf = bool(options.get("mergePdf", True))
        pdf_scale_mode = str(options.get("pdfScaleMode") or settings.get("pdfScaleMode") or "fixed_53")
        pdf_duplex = bool(options.get("pdfInsertBlankDuplex", settings.get("pdfInsertBlankDuplex", False)))
        check_bhp = bool(options.get("checkBhp", True))

        company_folder_name = sanitize_path_segment(f"{mst} - {company_name}", fallback=mst, max_len=96)
        period_folder_name = sanitize_path_segment(f"{from_date}_{to_date}", fallback="KyHienTai", max_len=40)
        run_dir = root_out / "HoaDon" / company_folder_name / period_folder_name
        run_dir.mkdir(parents=True, exist_ok=True)

        client = self._make_client(token)
        all_rows: list[dict[str, Any]] = []
        details: dict[str, dict[str, Any]] = {}
        pdf_entries: list[dict[str, Any]] = []
        cached_records_to_save: list[dict[str, Any]] = []

        # Bước 1: Kéo danh sách hóa đơn từ cổng Thuế
        try:
            for k in kinds:
                for f in forms:
                    if stop_event.is_set():
                        return {"ok": False, "code": "stopped", "message": "Đã dừng theo yêu cầu người dùng."}
                    self._emit(
                        "hddt_progress",
                        {"mst": mst, "phase": "search", "message": f"[{mst}] Đang tra cứu danh sách ({k}/{f})..."},
                    )
                    found = client.search_invoices(
                        kind=k,
                        form=f,
                        from_date=from_date,
                        to_date=to_date,
                        adj_only=adj_only,
                        stop_event=stop_event,
                        on_progress=lambda msg, cnt: self._emit(
                            "hddt_progress",
                            {"mst": mst, "phase": "search", "message": f"[{mst}] {msg}", "count": cnt},
                        ),
                    )
                    all_rows.extend(found)
        except HddtApiError as err:
            if err.code == "stopped":
                return {"ok": False, "code": "stopped", "message": "Đã dừng theo yêu cầu người dùng."}
            return {
                "ok": False,
                "code": err.code,
                "requiresWebview": err.status in (401, 403),
                "message": str(err),
            }

        all_rows = sort_invoices(all_rows)

        # Bước 2: Lập kế hoạch Đồng bộ thông minh 2 bước dựa trên SQLite `invoices_cache`
        cached_map = self.db.get_cached_invoice_map(mst)
        sync_plan = plan_two_step_sync(
            all_rows,
            cached_map,
            need_xml=export_xml,
            need_html=export_html,
            need_pdf=export_pdf,
        )

        # Tái sử dụng tệp đã có từ SQLite cho các hóa đơn không đổi trạng thái
        reused_count = 0
        for item in sync_plan["reused"]:
            row = item["row"]
            prev = item["cached"]
            rkey = str(row.get("_key") or normalize_invoice_key(row))
            reused_count += 1

            xml_p = Path(prev["xml_path"]) if prev.get("xml_path") else None
            if xml_p and xml_p.is_file():
                try:
                    details[rkey] = parse_invoice_xml(xml_p.read_bytes())
                except Exception:
                    pass
            elif isinstance(prev.get("meta"), dict) and prev["meta"].get("detail"):
                details[rkey] = parse_detail_json(prev["meta"]["detail"])

            pdf_p = Path(prev["pdf_path"]) if prev.get("pdf_path") else None
            if export_pdf and pdf_p and pdf_p.is_file():
                pdf_entries.append({"pdf_path": pdf_p, "row": row})

        # Bước 3 & 5: Tải mới / tải lại hóa đơn đổi trạng thái, lưu XML/HTML & in PDF Trống đồng qua CDP Pool
        to_download = sync_plan["toDownload"]
        downloaded_count = 0
        stopped_midway = False
        assets_extracted: list[str] = []

        pdf_pool: EdgeCdpPdfPool | None = None
        if export_pdf and to_download:
            pdf_pool = EdgeCdpPdfPool(
                worker_count=int(
                    options.get("pdfWorkerCount")
                    or settings.get("pdfWorkerCount")
                    or settings.get("pdfWorkers")
                    or 3
                ),
                scale_mode=pdf_scale_mode,
                cdp_renderer=self._cdp_renderer,
            )

        try:
            for idx, item in enumerate(to_download, start=1):
                if stop_event.is_set():
                    stopped_midway = True
                    break

                row = item["row"]
                rkey = str(row.get("_key") or normalize_invoice_key(row))
                is_pos = row.get("form") in ("pos", "mtt")
                base_name = build_invoice_base_filename(row)

                self._emit(
                    "hddt_progress",
                    {
                        "mst": mst,
                        "phase": "download",
                        "current": idx,
                        "total": len(to_download),
                        "message": f"[{mst}] Đang tải & xử lý HĐ {idx}/{len(to_download)}: {row.get('khhdon')}-{row.get('shdon')}",
                    },
                )

                try:
                    pkg = client.fetch_invoice_package(
                        row,
                        need_xml=True,
                        patient=True,
                        stop_event=stop_event,
                    )
                except HddtApiError as err:
                    if err.code == "stopped":
                        stopped_midway = True
                        break
                    # Không làm sập cả lô vì 1 hóa đơn lỗi lẻ
                    self._emit("hddt_log", {"message": f"[{mst}] Bỏ qua HĐ {base_name} do lỗi API: {err}"})
                    continue

                if pkg.get("cached_assets"):
                    assets_extracted.extend(pkg["cached_assets"])

                xml_path_str = ""
                html_path_str = ""
                pdf_path_str = ""
                parsed_detail: dict[str, Any] | None = None

                # Lưu XML nguyên byte gốc (bảo toàn chữ ký số iTaxViewer)
                if pkg.get("xml_bytes"):
                    try:
                        parsed_detail = parse_invoice_xml(pkg["xml_bytes"])
                    except Exception as err:
                        self._emit("hddt_log", {"message": f"[{mst}] Cảnh báo phân tích XML {base_name}: {err}"})
                    if export_xml:
                        xml_dir = run_dir / "XML" / ("MayTinhTien" if is_pos else "")
                        xml_dir.mkdir(parents=True, exist_ok=True)
                        xml_file = xml_dir / f"{base_name}.xml"
                        xml_file.write_bytes(pkg["xml_bytes"])
                        xml_path_str = str(xml_file)
                elif pkg.get("detail"):
                    parsed_detail = parse_detail_json(pkg["detail"])

                if parsed_detail is not None:
                    details[rkey] = parsed_detail

                # Lưu HTML gốc (nếu người dùng tick chọn HTML)
                if export_html and pkg.get("html_text"):
                    html_dir = run_dir / "HTML" / ("MayTinhTien" if is_pos else "") / base_name
                    html_dir.mkdir(parents=True, exist_ok=True)
                    html_file = html_dir / "invoice.html"
                    html_file.write_text(pkg["html_text"], encoding="utf-8")
                    # Lưu kèm ảnh / details.js cục bộ nếu có
                    for rel_name, file_bytes in (pkg.get("files") or {}).items():
                        leaf = rel_name.split("/")[-1]
                        if leaf.lower() != "invoice.html" and not leaf.lower().endswith(".xml"):
                            (html_dir / sanitize_path_segment(leaf, fallback="asset")).write_bytes(file_bytes)
                    html_path_str = str(html_file)

                # In PDF Trống đồng qua CDP Headless Edge (cả hóa đơn có mã & không mã `ttxly === 6`)
                if export_pdf and pdf_pool is not None:
                    prepared_html = prepare_invoice_html(
                        row,
                        parsed_detail,
                        html_text=pkg.get("html_text"),
                        zip_files=pkg.get("files"),
                        assets_dir=self._assets_dir,
                    )
                    pdf_bytes = pdf_pool.render_html_to_pdf(
                        prepared_html,
                        scale_mode=pdf_scale_mode,
                        fallback_title=f"{row.get('khhdon')}-{row.get('shdon')}",
                    )
                    pdf_dir = run_dir / "PDF" / ("MayTinhTien" if is_pos else "")
                    pdf_dir.mkdir(parents=True, exist_ok=True)
                    pdf_file = pdf_dir / f"{base_name}.pdf"
                    pdf_file.write_bytes(pdf_bytes)
                    pdf_path_str = str(pdf_file)
                    pdf_entries.append({"pdf_path": pdf_file, "row": row})

                downloaded_count += 1
                row["_artifacts"] = {
                    "xml_path": xml_path_str,
                    "html_path": html_path_str,
                    "pdf_path": pdf_path_str,
                    "detail_json": pkg.get("detail"),
                }
        finally:
            if pdf_pool is not None:
                pdf_pool.close()

        # Bước 4: Kiểm tra danh sách doanh nghiệp rủi ro BHP (cache 24h trong SQLite)
        illegal_hits: dict[str, Any] | None = {}
        bhp_from_cache = True
        if check_bhp and all_rows and not stop_event.is_set():
            partner_msts = [
                str(r.get("nbmst") if r.get("kind") == "purchase" else r.get("nmmst") or "").strip()
                for r in all_rows
            ]
            try:
                bhp_res = client.check_illegal_bhp(partner_msts, db=self.db, stop_event=stop_event)
                illegal_hits = bhp_res.get("hits") or {}
                bhp_from_cache = bool(bhp_res.get("fromCache", False))
            except HddtApiError as err:
                if err.code == "stopped":
                    stopped_midway = True
                else:
                    illegal_hits = None

        # Đánh giá rủi ro 3 màu + soi lệch JSON vs XML cho toàn bộ hóa đơn & lưu vào SQLite `invoices_cache`
        risk_counts = {"green": 0, "yellow": 0, "red": 0}
        for row in all_rows:
            rkey = str(row.get("_key") or normalize_invoice_key(row))
            risk = evaluate_invoice_risk(
                row,
                details.get(rkey),
                company_mst=mst,
                company_name=company_name,
                illegal_hits=illegal_hits,
            )
            risk_counts[risk["riskLevel"]] += 1

            art = row.get("_artifacts") or {}
            kind = str(row.get("kind") or "purchase")
            cached_records_to_save.append(
                {
                    "mst_cty": mst,
                    "kind": kind,
                    "form": str(row.get("form") or "hddt"),
                    "invoice_id": str(row.get("id") or rkey),
                    "khmshdon": str(row.get("khmshdon") or ""),
                    "khhdon": str(row.get("khhdon") or ""),
                    "shdon": str(row.get("shdon") or ""),
                    "tdlap": str(row.get("tdlap") or ""),
                    "partner_mst": str(row.get("nbmst") if kind == "purchase" else row.get("nmmst") or ""),
                    "partner_name": str(row.get("nbten") if kind == "purchase" else row.get("nmten") or ""),
                    "tgtcthue": float(row.get("tgtcthue") or 0),
                    "tgtthue": float(row.get("tgtthue") or 0),
                    "tgtttbso": float(row.get("tgtttbso") or 0),
                    "tthai": int(row.get("tthai") or 0),
                    "ttxly": int(row.get("ttxly") or 0),
                    "risk_level": risk["riskLevel"],
                    "risk_reasons": risk["notes"],
                    "xml_path": art.get("xml_path") or "",
                    "html_path": art.get("html_path") or "",
                    "pdf_path": art.get("pdf_path") or "",
                    "meta": {"detail": art.get("detail_json")} if art.get("detail_json") else {},
                }
            )

        sync_db_stats = self.db.upsert_invoices(cached_records_to_save)

        # Gộp PDF kẹp sổ (Bookkeeping PDF với Bookmarks + tùy chọn chèn trang trắng in 2 mặt)
        merged_pdf_info: dict[str, Any] | None = None
        if export_pdf and merge_pdf and pdf_entries:
            kind_tag = (
                "MuaVao-BanRa"
                if ("purchase" in kinds and "sold" in kinds)
                else ("BanRa" if "sold" in kinds else "MuaVao")
            )
            merged_path = run_dir / f"Gop_HoaDon_{kind_tag}_{period_folder_name}.pdf"
            merged_pdf_info = merge_pdfs_for_bookkeeping(
                pdf_entries,
                merged_path,
                insert_blank_duplex=pdf_duplex,
            )

        # Bước 6: Xuất Excel kế toán chuyên sâu tối đa 11 sheet (ngay cả khi bấm Dừng vẫn bảo toàn dữ liệu đã tải!)
        excel_info: dict[str, Any] | None = None
        if export_excel and all_rows:
            excel_name = build_excel_filename(
                mst,
                from_date,
                to_date,
                kinds=kinds,
                with_lines=True,
            )
            excel_path = run_dir / excel_name
            excel_info = export_hddt_workbook(
                all_rows,
                details,
                excel_path,
                opts={
                    "tuNgay": from_date,
                    "denNgay": to_date,
                    "mst": mst,
                    "company": company_name,
                    "entityType": entity_type,
                    "kinds": kinds,
                    "adjOnly": adj_only,
                    "withPdf": export_pdf,
                    "withLines": True,
                    "illegal": illegal_hits,
                    "stopped": stopped_midway,
                },
            )

        # Ghi nhận lượt dùng về Google Sheets bản quyền nếu có kết nối
        if self.license is not None and downloaded_count > 0:
            try:
                self.license.record_usage("hddt", 1)
            except Exception:
                pass

        extra = {
            "outputDir": str(run_dir),
            "excelPath": excel_info["outputPath"] if excel_info else "",
            "sheetCount": excel_info["sheetCount"] if excel_info else 0,
            "sheetNames": excel_info["sheetNames"] if excel_info else [],
            "mergedPdfPath": merged_pdf_info["outputPath"] if (merged_pdf_info and merged_pdf_info.get("ok")) else "",
            "mergedPdfPages": merged_pdf_info["totalPages"] if (merged_pdf_info and merged_pdf_info.get("ok")) else 0,
            "blankPagesInserted": merged_pdf_info["blankPagesInserted"] if (merged_pdf_info and merged_pdf_info.get("ok")) else 0,
            "totalInvoices": len(all_rows),
            "downloadedCount": downloaded_count,
            "reusedCount": reused_count,
            "statusChangedCount": sync_plan["stats"]["statusChangedCount"],
            "dbSyncStats": sync_db_stats,
            "redCount": risk_counts["red"],
            "yellowCount": risk_counts["yellow"],
            "greenCount": risk_counts["green"],
            "bhpFromCache": bhp_from_cache,
            "assetsExtracted": assets_extracted,
        }

        if stopped_midway:
            return {
                "ok": False,
                "code": "stopped",
                "processedCount": downloaded_count + reused_count,
                "message": (
                    f"Đã dừng an toàn — đã bảo toàn {downloaded_count} HĐ mới + {reused_count} HĐ đệm "
                    f"(Đỏ: {risk_counts['red']}, Vàng: {risk_counts['yellow']})."
                ),
                "extra": extra,
            }

        parts = [
            f"Tổng {len(all_rows)} HĐ (tải mới {downloaded_count}, dùng lại {reused_count}",
        ]
        if sync_plan["stats"]["statusChangedCount"] > 0:
            parts[-1] += f", đổi trạng thái {sync_plan['stats']['statusChangedCount']}"
        parts[-1] += ")"
        if excel_info:
            parts.append(f"Excel {excel_info['sheetCount']} sheet")
        if merged_pdf_info and merged_pdf_info.get("ok"):
            parts.append(f"PDF gộp {merged_pdf_info['totalPages']} trang")
        if risk_counts["red"] > 0:
            parts.append(f"{risk_counts['red']} cảnh báo Đỏ")

        return {
            "ok": True,
            "processedCount": len(all_rows),
            "message": " · ".join(parts),
            "extra": extra,
        }
