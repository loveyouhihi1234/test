"""Bộ xuất Excel kế toán chuyên sâu lên tới 11 sheet — chuyển thể 1-1 từ `content/hddt/report.js`.

Sử dụng thuần `openpyxl` (KHÔNG dùng Pandas) kèm bộ ghi OpenXML `.xlsx` thuần Python dự phòng
cho môi trường không cài gói ngoài, đảm bảo tạo tệp `.xlsx` hợp lệ trên mọi máy mà không còn
bất kỳ giới hạn 40MB/64MB nào của Chrome Extension.

Danh sách đầy đủ tối đa 11 sheet:
  1. DS hóa đơn
  2. DS HĐ mua vào (có cột Tài khoản có `1111`/`331`)
  3. DS HĐ bán ra
  4. Chi tiết sản phẩm (20 cột, gộp thông tin chung chỉ ở dòng đầu mỗi HĐ, Số lượng & Đơn giá `#,##0.00`)
  5. Chi tiết SP mua vào (21 cột có cột Tài khoản có `1111`/`331`)
  6. Chi tiết SP bán ra
  7. Kiểm tra rủi ro HĐ (xếp Đỏ -> Vàng -> Xanh, tô màu phân biệt)
  8. HĐ thay thế, điều chỉnh (so sánh ngang với HĐ gốc, tô vàng/xanh/đỏ/cam)
  9. Phụ lục giảm thuế GTGT (chuẩn mẫu HTKK: ẩn dòng 1–22, mục I & II từ dòng 30, giảm 8%)
 10. Bảng kê HĐKD (01-2) (cho Hộ kinh doanh `HKD`)
 11. Tờ khai 01GTGT (tham khảo) (cho Doanh nghiệp `DN` khi trọn 1 tháng hoặc 1 quý)
"""

from __future__ import annotations

import calendar
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from core.hddt.client import normalize_invoice_key, parse_date_flex
from core.hddt.xml_risk import (
    FORMS_LABEL,
    KINDS_LABEL,
    RISK_LEVEL_TEXT,
    TTHAI_LABEL,
    TTXLY_LABEL,
    counted,
    date_vn,
    evaluate_invoice_risk,
    evaluate_mst_risk,
    fmt_vnd,
    get_purchase_account_map,
    invoice_lines,
    is_adjusting,
    money_of,
    month_of,
    net_discount,
    original_lookup,
    pct_of,
    plain_text,
    rates_of,
    ref_key,
    round2,
    round_vnd,
    sort_invoices,
    vnd_of,
)

try:
    import openpyxl  # type: ignore
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # type: ignore
    from openpyxl.utils import get_column_letter as _oxl_col_letter  # type: ignore
except Exception:  # pragma: no cover - môi trường container không cài openpyxl
    openpyxl = None  # type: ignore

T_TEXT = "text"
T_INT = "int"
T_NUM = "number"
T_DEC2 = "dec2"

SAU_GIAM = 8
THEO_QD = 10
TEN_MAX = 150

# Cấu trúc cột DS hóa đơn (27 cột cơ sở + Tài khoản có cho Mua vào + Link PDF + 2 cột Rủi ro MST)
INVOICE_COLS: list[dict[str, Any]] = [
    {"header": "STT", "width": 6, "type": T_INT},
    {"header": "Loại", "width": 9},
    {"header": "Hình thức", "width": 15},
    {"header": "Kết quả kiểm tra", "width": 22},
    {"header": "Mẫu số", "width": 8},
    {"header": "Ký hiệu", "width": 10},
    {"header": "Số hóa đơn", "width": 11, "type": T_TEXT},
    {"header": "Ngày lập", "width": 11},
    {"header": "MST người bán", "width": 15, "type": T_TEXT},
    {"header": "Tên người bán", "width": 40},
    {"header": "Địa chỉ người bán", "width": 40},
    {"header": "MST người mua", "width": 15, "type": T_TEXT},
    {"header": "Tên người mua", "width": 40},
    {"header": "Địa chỉ người mua", "width": 40},
    {"header": "Tiền chưa thuế", "width": 16, "type": T_INT},
    {"header": "Tiền thuế", "width": 14, "type": T_INT},
    {"header": "Tiền phí", "width": 12, "type": T_INT},
    {"header": "Tổng thanh toán", "width": 16, "type": T_INT},
    {"header": "Tiền tệ", "width": 8},
    {"header": "Tỷ giá", "width": 10, "type": T_NUM},
    {"header": "Trạng thái", "width": 22},
    {"header": "Hóa đơn gốc", "width": 18},
    {"header": "Ngày ký", "width": 11},
    {"header": "Hình thức thanh toán", "width": 14},
    {"header": "XML gốc", "width": 18},
    {"header": "Nhà cung cấp HĐĐT", "width": 18},
    {"header": "Mã tra cứu", "width": 18, "type": T_TEXT},
]

TK_CO_COL = {"header": "Tài khoản có", "width": 14, "type": T_TEXT}
PDF_COLS = [{"header": "Link tra cứu HĐ gốc", "width": 30}]
MST_COLS = [
    {
        "header": "Kiểm tra rủi ro MST",
        "width": 22,
        "fills": {
            "Không có tên": "ok",
            "Có tên": "bad",
            "Có tên – HĐ bị nêu tên": "bad",
            "Không tra được": "warn",
            "Chưa tra (đã dừng)": "warn",
        },
    },
    {"header": "Chi tiết rủi ro MST", "width": 50},
]

# Chi phí quản lý cho Bảng kê 01-2/BK-HĐKD
HDKD_COSTS: list[tuple[str, re.Pattern[str] | None]] = [
    ("Chi phí nhân công", None),
    ("Chi phí điện", re.compile(r"(tiền điện|điện năng|điện sinh hoạt|điện sản xuất|điện kinh doanh|\bkwh\b)", re.I)),
    ("Chi phí nước", re.compile(r"(tiền nước|nước sạch|nước sinh hoạt|cấp nước|thoát nước)", re.I)),
    ("Chi phí viễn thông", re.compile(r"(viễn thông|internet|điện thoại|di động|truyền hình|wifi|cáp quang|thuê bao)", re.I)),
    (
        "Chi phí thuê kho bãi, mặt bằng kinh doanh",
        re.compile(r"(tiền thuê|thuê\s+(kho|bãi|mặt bằng|nhà|căn hộ|văn phòng|cửa hàng|xưởng|ki[- ]?ốt))", re.I),
    ),
    ("Chi phí quản lý (văn phòng phẩm, công cụ, dụng cụ…)", None),
    ("Chi phí khác (hội nghị, công tác phí, thuê ngoài khác, phí, lệ phí…)", None),
]
OTHER_COST_IDX = len(HDKD_COSTS) - 1
SERVICE_RE = re.compile(r"(?<!\w)(phí|cước|dịch vụ|dịch thuật|tư vấn|vận chuyển|thuê|vé)(?!\w)", re.I | re.U)
SERVICE_UNIT_RE = re.compile(r"^(lần|chuyến|lô|trang|vé|gói|tháng|năm|ngày|giờ|người|hợp đồng|khóa|suất)$", re.I)

# Cột cho sheet HĐ thay thế, điều chỉnh
ADJ_INFO = [
    ("khmshdon", "Mẫu số", 7, ""),
    ("khhdon", "Ký hiệu", 9, ""),
    ("shdon", "Số HĐ", 9, ""),
    ("ngay", "Ngày lập", 11, ""),
    ("nbmst", "MST người bán", 14, ""),
    ("nbten", "Tên người bán", 30, ""),
    ("nbdchi", "Địa chỉ người bán", 30, ""),
    ("nmmst", "MST người mua", 14, ""),
    ("nmten", "Tên người mua", 30, ""),
    ("nmdchi", "Địa chỉ người mua", 30, ""),
    ("cthue", "Tiền chưa thuế", 14, "Int"),
    ("thue", "Tiền thuế", 12, "Int"),
    ("tong", "Tổng thanh toán", 14, "Int"),
    ("tthai", "Trạng thái", 18, ""),
]
ADJ_LINE = [
    ("tchat", "Tính chất", 14, ""),
    ("ten", "Tên hàng hóa, dịch vụ", 36, ""),
    ("dvt", "ĐVT", 8, ""),
    ("sl", "Số lượng", 10, "Dec"),
    ("dgia", "Đơn giá", 13, "Dec"),
    ("tsuat", "Thuế suất", 9, ""),
    ("thtien", "Thành tiền", 14, "Int"),
    ("tthue", "Tiền thuế", 12, "Int"),
]
ADJ_LEFT = [*ADJ_INFO, ("lydo", "Lý do", 30, ""), *ADJ_LINE]
ADJ_RIGHT = [*ADJ_INFO, *ADJ_LINE]
ADJ_MONEY_KEYS = {"cthue", "thue", "tong"}


def _col_letter(index_0: int) -> str:
    n = index_0 + 1
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _row_key(r: dict[str, Any]) -> str:
    return str(r.get("_key") or r.get("key") or normalize_invoice_key(r))


def _detail_of(details: dict[str, dict[str, Any]], r: dict[str, Any]) -> dict[str, Any] | None:
    return details.get(_row_key(r))


def _head_of(details: dict[str, dict[str, Any]], r: dict[str, Any]) -> dict[str, Any]:
    d = _detail_of(details, r)
    return (d or {}).get("head") or {}


def _xml_state(details: dict[str, dict[str, Any]], r: dict[str, Any]) -> str:
    if int(r.get("ttxly") or 0) == 6:
        return "Không (HĐ không mã)"
    d = _detail_of(details, r)
    if not d:
        return ""
    return "Có" if d.get("source") == "xml" else "Không"


def _link_cell(lookup: dict[str, str]) -> Any:
    link = lookup.get("link") or ""
    if not link:
        return ""
    return {"link": link} if len(link) <= 255 else link


def _total_r2(items: list[Any], fn) -> float:
    return round2(sum((fn(x) or 0.0) for x in items))


def _line_key(l: dict[str, Any]) -> str:
    return re.sub(r"\s+", " ", str(l.get("ten") or "").lower()).strip()


def _same_val(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        try:
            return abs(float(a or 0) - float(b or 0)) < 0.005
        except (TypeError, ValueError):
            return False
    return plain_text(str(a or "")) == plain_text(str(b or ""))


def _prefix_ratio(a: str, b: str) -> float:
    i = 0
    lim = min(len(a), len(b))
    while i < lim and a[i] == b[i]:
        i += 1
    return i / max(len(a), len(b), 1)


def _match_lines(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[tuple[dict[str, Any] | None, dict[str, Any] | None]]:
    used: set[int] = set()
    hit = [-1] * len(left)

    def take(pred) -> None:
        for k, l_item in enumerate(left):
            if hit[k] >= 0:
                continue
            for j, r_item in enumerate(right):
                if j not in used and pred(l_item, r_item):
                    used.add(j)
                    hit[k] = j
                    break

    take(lambda l, x: bool(_line_key(x)) and _line_key(x) == _line_key(l))
    take(lambda l, x: bool(l.get("ma")) and x.get("ma") == l.get("ma"))
    take(
        lambda l, x: str(l.get("dvt") or "").lower() == str(x.get("dvt") or "").lower()
        and l.get("tchat") == x.get("tchat")
        and (
            _prefix_ratio(_line_key(l), _line_key(x)) >= 0.6
            or (
                l.get("thtien") is not None
                and l.get("thtien") == x.get("thtien")
                and _prefix_ratio(_line_key(l), _line_key(x)) >= 0.3
            )
        )
    )

    pairs: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
        (l_item, right[hit[k]] if hit[k] >= 0 else None) for k, l_item in enumerate(left)
    ]
    for j, r_item in enumerate(right):
        if j not in used:
            pairs.append((None, r_item))
    return pairs


# ---------------------------------------------------------------------------
# Các hàm dựng từng Sheet kế toán (chuẩn 100% cấu trúc `report.js`)
# ---------------------------------------------------------------------------


def _build_invoice_sheet(
    name: str,
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    *,
    with_pdf: bool,
    mst_check: bool,
    illegal_hits: dict[str, Any] | None,
) -> dict[str, Any]:
    is_purchase = name == "DS HĐ mua vào"
    account_map = get_purchase_account_map(rows) if is_purchase else {}
    base_cols = [INVOICE_COLS[0], INVOICE_COLS[1], TK_CO_COL, *INVOICE_COLS[2:]] if is_purchase else list(INVOICE_COLS)
    columns = [*base_cols, *(PDF_COLS if with_pdf else []), *(MST_COLS if mst_check else [])]

    ordered = [(r, money_of(r)) for r in sort_invoices(rows)]
    out_rows: list[list[Any]] = []
    for idx, (r, m) in enumerate(ordered, start=1):
        h = _head_of(details, r)
        nb_dchi = h.get("nbdchi") or r.get("nbdchi") or ""
        nm_dchi = h.get("nmdchi") or r.get("nmdchi") or ""
        lookup = original_lookup(r, h)
        kind_lbl = KINDS_LABEL.get(str(r.get("kind") or "purchase"), "")
        form_lbl = FORMS_LABEL.get(str(r.get("form") or "hddt"), "HĐĐT")
        sign_d = date_vn((h.get("seller") or {}).get("time")) if h.get("seller") else ""

        row_cells: list[Any] = [idx, kind_lbl]
        if is_purchase:
            row_cells.append(account_map.get(_row_key(r), "1111"))
        row_cells.extend(
            [
                form_lbl,
                TTXLY_LABEL.get(int(r.get("ttxly") or 0), ""),
                r.get("khmshdon") or "",
                r.get("khhdon") or "",
                str(r.get("shdon") or ""),
                date_vn(r.get("tdlap")),
                r.get("nbmst") or "",
                r.get("nbten") or "",
                nb_dchi,
                r.get("nmmst") or "",
                r.get("nmten") or "",
                nm_dchi,
                m["cthue"],
                m["thue"],
                m["phi"] or None,
                m["tong"],
                r.get("dvtte") or "VND",
                r.get("tgia") if str(r.get("dvtte") or "VND").upper() != "VND" else None,
                TTHAI_LABEL.get(int(r.get("tthai") or 0), ""),
                r.get("goc") or "",
                sign_d,
                h.get("httt") or r.get("httt") or r.get("thtttoan") or "",
                _xml_state(details, r),
                lookup["name"],
                lookup["code"],
            ]
        )
        if with_pdf:
            row_cells.append(_link_cell(lookup))
        if mst_check:
            lbl, det = evaluate_mst_risk(r, illegal_hits)
            row_cells.extend([lbl, det])
        out_rows.append(row_cells)

    tot_pre = 15 if is_purchase else 14
    total_row: list[Any] = [""] * tot_pre
    total_row[1] = "Tổng"
    total_row.extend(
        [
            _total_r2(ordered, lambda x: x[1]["cthue"]),
            _total_r2(ordered, lambda x: x[1]["thue"]),
            _total_r2(ordered, lambda x: x[1]["phi"]),
            _total_r2(ordered, lambda x: x[1]["tong"]),
        ]
    )
    out_rows.append(total_row)

    return {"name": name, "columns": columns, "rows": out_rows, "totalRow": True}


def _build_lines_sheet(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    sheet_name: str = "Chi tiết sản phẩm",
) -> dict[str, Any]:
    is_purchase = sheet_name == "Chi tiết SP mua vào"
    account_map = get_purchase_account_map(rows) if is_purchase else {}
    out_rows: list[list[Any]] = []

    s_thtien = 0.0
    s_thue = 0.0
    s_line_thtien = 0.0
    s_line_thue = 0.0
    invoice_index = 0

    for r in sort_invoices(rows):
        d = _detail_of(details, r)
        if not d or not d.get("lines"):
            continue
        invoice_index += 1
        h = d.get("head") or {}
        kind = str(r.get("kind") or "purchase")
        p_mst = r.get("nbmst") if kind == "purchase" else r.get("nmmst")
        p_ten = r.get("nbten") if kind == "purchase" else r.get("nmten")
        p_dchi = (h.get("nbdchi") or r.get("nbdchi") or "") if kind == "purchase" else (h.get("nmdchi") or r.get("nmdchi") or "")
        lines = invoice_lines(r, d)
        m = money_of(r)
        tk_co = account_map.get(_row_key(r), "1111") if is_purchase else ""

        s_thtien += float(m["cthue"] or 0.0)
        s_thue += float(m["thue"] or 0.0)

        for idx, l in enumerate(lines):
            is_first = idx == 0
            s_line_thtien += float(l.get("thtien") or 0.0)
            s_line_thue += float(l.get("tthue") or 0.0)

            cells: list[Any] = [
                invoice_index if is_first else "",
                KINDS_LABEL.get(kind, "") if is_first else "",
            ]
            if is_purchase:
                cells.append(tk_co if is_first else "")
            cells.extend(
                [
                    r.get("khmshdon") if is_first else "",
                    r.get("khhdon") if is_first else "",
                    str(r.get("shdon") or "") if is_first else "",
                    date_vn(r.get("tdlap")) if is_first else "",
                    p_mst if is_first else "",
                    p_ten if is_first else "",
                    p_dchi if is_first else "",
                    l.get("tchat") or "",
                    l.get("ten") or "",
                    l.get("dvt") or "",
                    l.get("sl"),
                    l.get("dgia"),
                    l.get("ck"),
                    l.get("thtien"),
                    l.get("tsuat") or "",
                    l.get("tthue"),
                    m["cthue"] if is_first else "",
                    m["thue"] if is_first else "",
                ]
            )
            out_rows.append(cells)

    tot_pre = 16 if is_purchase else 15
    total_row: list[Any] = [""] * tot_pre
    total_row[1] = "Tổng"
    total_row.extend([round2(s_line_thtien), "", round2(s_line_thue), round2(s_thtien), round2(s_thue)])
    out_rows.append(total_row)

    columns: list[dict[str, Any]] = [
        {"header": "STT", "width": 6, "type": T_INT},
        {"header": "Loại", "width": 9},
        *([TK_CO_COL] if is_purchase else []),
        {"header": "Mẫu số", "width": 8},
        {"header": "Ký hiệu", "width": 10},
        {"header": "Số hóa đơn", "width": 11, "type": T_TEXT},
        {"header": "Ngày lập", "width": 11},
        {"header": "MST đối tác", "width": 15, "type": T_TEXT},
        {"header": "Tên đối tác", "width": 36},
        {"header": "Địa chỉ đối tác", "width": 45},
        {"header": "Tính chất", "width": 18},
        {"header": "Tên hàng hóa, dịch vụ", "width": 48},
        {"header": "ĐVT", "width": 9},
        {"header": "Số lượng", "width": 12, "type": T_DEC2},
        {"header": "Đơn giá", "width": 14, "type": T_DEC2},
        {"header": "Chiết khấu", "width": 12, "type": T_INT},
        {"header": "Thành tiền", "width": 16, "type": T_INT},
        {"header": "Thuế suất", "width": 10},
        {"header": "Tiền thuế", "width": 14, "type": T_INT},
        {"header": "Tổng thành tiền", "width": 16, "type": T_INT},
        {"header": "Tổng tiền thuế", "width": 14, "type": T_INT},
    ]
    return {"name": sheet_name, "columns": columns, "rows": out_rows, "totalRow": True}


def _build_risk_sheet(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    opts: dict[str, Any],
) -> dict[str, Any]:
    evaluated = [
        (
            r,
            evaluate_invoice_risk(
                r,
                _detail_of(details, r),
                company_mst=str(opts.get("mst") or ""),
                company_name=str(opts.get("company") or ""),
                illegal_hits=opts.get("illegal"),
            ),
        )
        for r in sort_invoices(rows)
    ]
    evaluated.sort(key=lambda pair: -pair[1]["level"])

    summary = {"ok": 0, "warn": 0, "bad": 0}
    out_rows: list[list[Any]] = []
    for idx, (r, x) in enumerate(evaluated, start=1):
        summary[("ok", "warn", "bad")[x["level"]]] += 1
        h = _head_of(details, r)
        sign_d = date_vn((h.get("seller") or {}).get("time")) if h.get("seller") else ""
        out_rows.append(
            [
                idx,
                RISK_LEVEL_TEXT[x["level"]],
                "; ".join(x["notes"]) if x["notes"] else "Không phát hiện vấn đề",
                KINDS_LABEL.get(str(r.get("kind") or "purchase"), ""),
                FORMS_LABEL.get(str(r.get("form") or "hddt"), "HĐĐT"),
                r.get("khmshdon") or "",
                r.get("khhdon") or "",
                str(r.get("shdon") or ""),
                date_vn(r.get("tdlap")),
                sign_d,
                r.get("nbmst") or "",
                r.get("nbten") or "",
                r.get("nmmst") or "",
                r.get("nmten") or "",
                money_of(r)["tong"],
                h.get("httt") or r.get("httt") or r.get("thtttoan") or "",
                TTHAI_LABEL.get(int(r.get("tthai") or 0), ""),
                TTXLY_LABEL.get(int(r.get("ttxly") or 0), ""),
                x["math"],
                x["sig"],
                x["signer"],
            ]
        )

    columns = [
        {"header": "STT", "width": 6, "type": T_INT},
        {"header": "Kết quả", "width": 11, "fills": {"Hợp lệ": "ok", "Lưu ý": "warn", "Cảnh báo": "bad"}},
        {"header": "Chi tiết", "width": 60},
        {"header": "Loại", "width": 9},
        {"header": "Hình thức", "width": 15},
        {"header": "Mẫu số", "width": 8},
        {"header": "Ký hiệu", "width": 10},
        {"header": "Số hóa đơn", "width": 11, "type": T_TEXT},
        {"header": "Ngày lập", "width": 11},
        {"header": "Ngày ký", "width": 11},
        {"header": "MST người bán", "width": 15, "type": T_TEXT},
        {"header": "Tên người bán", "width": 36},
        {"header": "MST người mua", "width": 15, "type": T_TEXT},
        {"header": "Tên người mua", "width": 36},
        {"header": "Tổng thanh toán", "width": 16, "type": T_INT},
        {"header": "Hình thức thanh toán", "width": 14},
        {"header": "Trạng thái", "width": 22},
        {"header": "Kết quả kiểm tra", "width": 22},
        {"header": "Đối chiếu số học", "width": 22},
        {"header": "Chữ ký số (có trong XML)", "width": 24},
        {"header": "Đơn vị ký số", "width": 40},
    ]
    return {"name": "Kiểm tra rủi ro HĐ", "columns": columns, "rows": out_rows, "summary": summary}


def _side_info(row: dict[str, Any], d: dict[str, Any] | None) -> dict[str, Any]:
    h = (d or {}).get("head") or {}
    m = money_of(row)
    rel = h.get("related") or {}
    return {
        "khmshdon": row.get("khmshdon") or "",
        "khhdon": row.get("khhdon") or "",
        "shdon": str(row.get("shdon") or ""),
        "ngay": date_vn(row.get("tdlap")),
        "nbmst": row.get("nbmst") or "",
        "nbten": row.get("nbten") or "",
        "nbdchi": h.get("nbdchi") or row.get("nbdchi") or "",
        "nmmst": row.get("nmmst") or "",
        "nmten": row.get("nmten") or "",
        "nmdchi": h.get("nmdchi") or row.get("nmdchi") or "",
        "cthue": m["cthue"],
        "thue": m["thue"],
        "tong": m["tong"],
        "tthai": TTHAI_LABEL.get(int(row.get("tthai") or 0), ""),
        "lydo": rel.get("gchu") or "",
    }


def _row_from_head(h: dict[str, Any], ref_row: dict[str, Any]) -> dict[str, Any]:
    return {
        "_key": f"goc:{ref_key(h)}",
        "kind": ref_row.get("kind"),
        "form": ref_row.get("form"),
        "khmshdon": h.get("khmshdon"),
        "khhdon": h.get("khhdon"),
        "shdon": h.get("shdon"),
        "tdlap": h.get("nlap"),
        "nbmst": h.get("nbmst"),
        "nbten": h.get("nbten"),
        "nmmst": h.get("nmmst"),
        "nmten": h.get("nmten"),
        "tgtcthue": h.get("tgtcthue"),
        "tgtthue": h.get("tgtthue"),
        "tgtphi": None,
        "tgtttbso": h.get("tgtttbso"),
        "dvtte": h.get("dvtte"),
        "tgia": h.get("tgia"),
        "tthai": None,
        "rates": [],
    }


def _build_adjust_sheet(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    opts: dict[str, Any],
) -> dict[str, Any] | None:
    adj = [r for r in sort_invoices(rows) if is_adjusting(r)]
    if not adj:
        return None
    originals: dict[str, dict[str, Any]] = opts.get("originals") or {}
    by_ref = {ref_key(r): r for r in rows}
    l0 = 1
    r0 = l0 + len(ADJ_LEFT) + 1
    total_cols = r0 + len(ADJ_RIGHT)

    out: list[list[Any]] = []
    row_props: dict[int, dict[str, Any]] = {}
    merges: list[str] = []

    def push(cells: list[Any], props: dict[str, Any] | None = None) -> None:
        if props:
            row_props[len(out)] = props
        out.append(cells)

    push([{"v": "HÓA ĐƠN THAY THẾ, ĐIỀU CHỈNH – SO SÁNH VỚI HÓA ĐƠN GỐC", "s": "big"}], {"ht": 20})

    legend: list[Any] = [""] * total_cols
    tu = opts.get("tuNgay") or ""
    den = opts.get("denNgay") or ""
    legend[0] = f"Từ ngày {tu} đến ngày {den}" if tu else ""
    legend[l0 + 5] = {"v": "Ô khác HĐ gốc", "s": "chg"}
    legend[l0 + 6] = {"v": "Dòng hàng mới", "s": "new"}
    legend[l0 + 8] = {"v": "Dòng chỉ có ở HĐ gốc", "s": "gone"}
    legend[l0 + 9] = {"v": "HĐ gốc ngoài khoảng ngày", "s": "out"}
    push(legend)

    g_row: list[Any] = [""] * total_cols
    g_row[0] = {"v": "STT", "s": "hd"}
    for i in range(len(ADJ_LEFT)):
        g_row[l0 + i] = {"v": "HÓA ĐƠN THAY THẾ / ĐIỀU CHỈNH" if i == 0 else "", "s": "hd"}
    for i in range(len(ADJ_RIGHT)):
        g_row[r0 + i] = {"v": "HÓA ĐƠN GỐC (BỊ THAY THẾ / ĐIỀU CHỈNH)" if i == 0 else "", "s": "hd"}
    push(g_row, {"ht": 18})

    hd_row: list[Any] = [""] * total_cols
    hd_row[0] = {"v": "", "s": "hd"}
    for i, (_, title, _, _) in enumerate(ADJ_LEFT):
        hd_row[l0 + i] = {"v": title, "s": "hd"}
    for i, (_, title, _, _) in enumerate(ADJ_RIGHT):
        hd_row[r0 + i] = {"v": title, "s": "hd"}
    push(hd_row, {"ht": 30})
    merges.extend(
        [
            "A3:A4",
            f"{_col_letter(l0)}3:{_col_letter(l0 + len(ADJ_LEFT) - 1)}3",
            f"{_col_letter(r0)}3:{_col_letter(r0 + len(ADJ_RIGHT) - 1)}3",
        ]
    )

    def st(base: str, typ: str) -> str:
        return f"cell{typ}" if base == "cell" else f"{base}{typ}"

    for n, r in enumerate(adj, start=1):
        ld = _detail_of(details, r)
        k = ref_key(r.get("gocRef") or r.get("hdg"))
        in_range = by_ref.get(k)
        orig_ext = None if in_range else originals.get(k)
        if in_range:
            right_obj = {"row": in_range, "d": _detail_of(details, in_range), "out": False}
        elif orig_ext:
            right_obj = {"row": _row_from_head(orig_ext.get("head") or {}, r), "d": orig_ext, "out": True}
        else:
            right_obj = None

        li = _side_info(r, ld)
        ri = _side_info(right_obj["row"], right_obj["d"]) if right_obj else None
        if right_obj and right_obj["out"] and ri is not None:
            ri["tthai"] = "Ngoài khoảng ngày đang tải"

        left_lines = invoice_lines(r, ld) if (ld and ld.get("lines")) else []
        right_lines = (
            invoice_lines(right_obj["row"], right_obj["d"])
            if (right_obj and right_obj["d"] and right_obj["d"].get("lines"))
            else []
        )
        pairs = _match_lines(left_lines, right_lines)
        is_replace = int(r.get("tthai") or 0) == 2
        height = max(1, len(pairs))

        for j in range(height):
            cells: list[Any] = [""] * total_cols
            cells[0] = {"v": n if j == 0 else "", "s": "cell"}
            pl, pr = pairs[j] if j < len(pairs) else (None, None)

            for i, (key, _, _, typ) in enumerate(ADJ_LEFT):
                is_line = i >= len(ADJ_INFO) + 1
                v: Any = ""
                base = "cell"
                if not is_line:
                    if j == 0:
                        v = li.get(key)
                        if (
                            ri
                            and key not in ("lydo", "tthai", "ngay", "shdon", "khhdon", "khmshdon")
                            and (is_replace or key not in ADJ_MONEY_KEYS)
                            and v not in ("", None)
                            and ri.get(key) not in ("", None)
                            and not _same_val(v, ri.get(key))
                        ):
                            base = "chg"
                elif pl is not None:
                    v = pl.get(key)
                    if pr is None:
                        base = "new"
                    elif key != "tchat" and not _same_val(v if v is not None else "", pr.get(key) if pr.get(key) is not None else ""):
                        base = "chg"
                cells[l0 + i] = {"v": "" if v is None else v, "s": st(base, typ)}

            for i, (key, _, _, typ) in enumerate(ADJ_RIGHT):
                is_line = i >= len(ADJ_INFO)
                v = ""
                base = "cell"
                if not is_line:
                    if j == 0:
                        v = ri.get(key) if ri else (f"Chưa có dữ liệu HĐ gốc {r.get('goc') or ''}" if i == 0 else "")
                        if right_obj and right_obj["out"]:
                            base = "out"
                elif pr is not None:
                    v = pr.get(key)
                    if pl is None:
                        base = "gone"
                cells[r0 + i] = {"v": "" if v is None else v, "s": st(base, typ)}

            push(cells)

    widths: list[float] = [5.0] + [12.0] * (total_cols - 1)
    for i, (_, _, w, _) in enumerate(ADJ_LEFT):
        widths[l0 + i] = float(w)
    widths[r0 - 1] = 2.0
    for i, (_, _, w, _) in enumerate(ADJ_RIGHT):
        widths[r0 + i] = float(w)

    return {
        "name": "HĐ thay thế, điều chỉnh",
        "layout": True,
        "rows": out,
        "rowProps": row_props,
        "merges": merges,
        "widths": widths,
        "freeze": "A5",
    }


def _items8(r: dict[str, Any], details: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    d = _detail_of(details, r)
    if d and d.get("lines"):
        items = [l for l in invoice_lines(r, d) if pct_of(l.get("tsuat")) == SAU_GIAM and l.get("thtien")]
        if items:
            return net_discount(items)
    return [
        {"ten": "", "thtien": x.get("thtien"), "tthue": x.get("tthue")}
        for x in rates_of(r)
        if pct_of(x.get("tsuat")) == SAU_GIAM
    ]


def _build_reduction_sheet(rows: list[dict[str, Any]], details: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Phụ lục giảm thuế GTGT chuẩn mẫu tải lên HTKK (ẩn dòng 1–22, mục I & II từ dòng 30)."""
    sections = [
        {
            "kind": "purchase",
            "title": "I. Hàng hóa, dịch vụ mua vào trong kỳ được áp dụng mức thuế suất thuế giá trị gia tăng 8% (áp dụng cho người nộp thuế kê khai theo phương pháp khấu trừ thuế)",
            "heads": [
                "STT",
                "Tên hàng hóa, dịch vụ",
                "Giá trị hàng hóa, dịch vụ mua vào chưa có thuế GTGT được khấu trừ trong kỳ",
                "Thuế GTGT của hàng hóa, dịch vụ mua vào được khấu trừ trong kỳ",
            ],
            "codes": ["(1)", "(2)", "(3)", "(4)"],
            "hts": [19.5, 15.75, 21.75],
        },
        {
            "kind": "sold",
            "title": "II. Hàng hóa, dịch vụ bán ra trong kỳ",
            "heads": [
                "STT",
                "Tên hàng hóa, dịch vụ",
                "Giá trị hàng hóa, dịch vụ chưa có thuế GTGT",
                "Thuế suất thuế GTGT theo quy định",
                "Thuế suất  thuế GTGT sau giảm",
                "Thuế GTGT của hàng hóa, dịch vụ bán ra được giảm",
            ],
            "codes": ["(1)", "(2)", "(3)", "(4)", "(5)=(4)x80%", "(6)=(3)x[(4)-(5)]"],
            "hts": [40.5, 15.75, 31.95],
        },
    ]

    out: list[list[Any]] = []
    row_props: dict[int, dict[str, Any]] = {}
    merges: list[str] = []

    def push(cells: list[Any], props: dict[str, Any] | None = None) -> None:
        if props:
            row_props[len(out)] = props
        out.append(cells)

    for _ in range(22):
        push([], {"ht": 15.75, "hidden": True})
    push([])
    push([])

    for sec in sections:
        push([None, {"v": sec["title"], "s": "title"}], {"ht": 15.75})
        top = len(out) + 1
        for i, ht in enumerate(sec["hts"]):
            push([None, *[{"v": v if i == 0 else "", "s": "head"} for v in sec["heads"]]], {"ht": ht})
        for j in range(len(sec["heads"])):
            col_c = "BCDEFG"[j]
            merges.append(f"{col_c}{top}:{col_c}{top + 2}")
        push([None, *[{"v": v, "s": "head"} for v in sec["codes"]]], {"ht": 15.75})

        stt = 0
        for r in sort_invoices(rows):
            if r.get("kind") != sec["kind"] or not counted(r):
                continue
            for l in _items8(r, details):
                gt = vnd_of(r, l.get("thtien")) or 0
                ten = (l.get("ten") or f"Hàng hóa, dịch vụ theo hóa đơn {r.get('khhdon')}-{r.get('shdon')}")[:TEN_MAX]
                stt += 1
                if sec["kind"] == "purchase":
                    cells = [
                        {"v": ten, "s": "text"},
                        {"v": gt, "s": "int"},
                        {"v": vnd_of(r, l.get("tthue")) or 0, "s": "int"},
                    ]
                else:
                    cells = [
                        {"v": ten, "s": "text"},
                        {"v": gt, "s": "int"},
                        {"v": THEO_QD, "s": "int"},
                        {"v": SAU_GIAM, "s": "dec"},
                        {"v": round_vnd((gt * (THEO_QD - SAU_GIAM)) / 100.0), "s": "int"},
                    ]
                push([None, {"v": stt, "s": "stt"}, *cells], {"ht": 15})

    return {
        "name": "Phụ lục giảm thuế GTGT",
        "layout": True,
        "rows": out,
        "rowProps": row_props,
        "merges": merges,
        "widths": [3.9, 9.1, 43.3, 19.9, 22.6, 10.3, 23.9],
    }


def _build_hdkd_sheet(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    opts: dict[str, Any],
) -> dict[str, Any] | None:
    buys = [r for r in sort_invoices(rows) if r.get("kind") == "purchase" and counted(r)]
    if not buys:
        return None

    items: dict[str, dict[str, Any]] = {}
    costs = [0.0] * len(HDKD_COSTS)

    for r in buys:
        d = _detail_of(details, r)
        all_lines = invoice_lines(r, d) if (d and d.get("lines")) else []
        goods = net_discount([l for l in all_lines if l.get("tchat") not in ("Phí, lệ phí", "Ghi chú, diễn giải") and (l.get("thtien") or l.get("sl"))])
        if not d or (not goods and not any(l.get("tchat") == "Phí, lệ phí" for l in all_lines)):
            ten = f"Hàng hóa, dịch vụ theo hóa đơn {r.get('khhdon')}-{r.get('shdon')}"
            items[ten] = {"ten": ten, "dvt": "", "sl": None, "tt": vnd_of(r, money_of(r)["tong"]) or 0.0}
            continue

        for l in all_lines:
            if l.get("tchat") == "Phí, lệ phí":
                costs[OTHER_COST_IDX] += vnd_of(r, l.get("thtien")) or 0.0

        for l in goods:
            tt = vnd_of(r, float(l.get("thtien") or 0.0) + float(l.get("tthue") or 0.0)) or 0.0
            probe = f"{l.get('ten') or ''} {l.get('dvt') or ''}"
            matched_cost = -1
            for ci, (_, pat) in enumerate(HDKD_COSTS):
                if pat and pat.search(probe):
                    matched_cost = ci
                    break
            if matched_cost >= 0 or SERVICE_RE.search(str(l.get("ten") or "")) or SERVICE_UNIT_RE.search(str(l.get("dvt") or "").strip()):
                costs[matched_cost if matched_cost >= 0 else OTHER_COST_IDX] += tt
                continue

            key = f"{_line_key(l)}|{str(l.get('dvt') or '').lower().strip()}"
            it = items.setdefault(key, {"ten": l.get("ten") or "", "dvt": l.get("dvt") or "", "sl": None, "tt": 0.0})
            if l.get("sl") is not None:
                delta_sl = 0.0 if l.get("tchat") == "Chiết khấu thương mại" else float(l["sl"])
                it["sl"] = round2((it["sl"] or 0.0) + delta_sl)
            it["tt"] += tt

    out: list[list[Any]] = []
    row_props: dict[int, dict[str, Any]] = {}
    merges: list[str] = []

    def push(cells: list[Any], props: dict[str, Any] | None = None) -> None:
        if props:
            row_props[len(out)] = props
        out.append(cells)

    tu = opts.get("tuNgay") or ""
    den = opts.get("denNgay") or ""
    company = opts.get("company") or ""
    mst = opts.get("mst") or ""

    push([{"v": "BẢNG KÊ HOẠT ĐỘNG KINH DOANH TRONG KỲ CỦA HỘ KINH DOANH, CÁ NHÂN KINH DOANH (Mẫu số 01-2/BK-HĐKD)", "s": "big"}], {"ht": 20})
    push([f"Kỳ tính thuế: từ ngày {tu} đến ngày {den}"])
    push([f"Người nộp thuế: {company}{f'   ·   Mã số thuế: {mst}' if mst else ''}"])
    push([{"v": "Lập tự động từ hóa đơn mua vào: Nhập trong kỳ = giá mua gồm thuế GTGT. Tồn đầu kỳ, Xuất trong kỳ (theo giá vốn) do kế toán điền, Tồn cuối kỳ tự tính.", "s": "note"}])
    push([])
    push([{"v": "A. Vật liệu, dụng cụ, sản phẩm, hàng hóa", "s": "title"}])

    top = len(out) + 1
    push([{"v": v, "s": "hd"} for v in ["STT", "Vật liệu, dụng cụ, sản phẩm, hàng hóa", "Đơn vị tính", "Tồn đầu kỳ", "", "Nhập trong kỳ", "", "Xuất trong kỳ", "", "Tồn cuối kỳ", ""]], {"ht": 18})
    push([{"v": v, "s": "hd"} for v in ["", "", "", "Số lượng", "Thành tiền", "Số lượng", "Thành tiền", "Số lượng", "Thành tiền", "Số lượng", "Thành tiền"]], {"ht": 18})
    merges.extend([f"A{top}:A{top + 1}", f"B{top}:B{top + 1}", f"C{top}:C{top + 1}", f"D{top}:E{top}", f"F{top}:G{top}", f"H{top}:I{top}", f"J{top}:K{top}"])

    first = len(out) + 1
    for i, it in enumerate(sorted(items.values(), key=lambda x: str(x["ten"]).lower()), start=1):
        n = len(out) + 1
        push(
            [
                {"v": i, "s": "cell"},
                {"v": it["ten"], "s": "cell"},
                {"v": it["dvt"], "s": "cell"},
                {"v": "", "s": "cellDec"},
                {"v": "", "s": "cellInt"},
                {"v": "" if it["sl"] is None else it["sl"], "s": "cellDec"},
                {"v": round2(it["tt"]), "s": "cellInt"},
                {"v": "", "s": "cellDec"},
                {"v": "", "s": "cellInt"},
                {"f": f"D{n}+F{n}-H{n}", "s": "cellDec"},
                {"f": f"E{n}+G{n}-I{n}", "s": "cellInt"},
            ]
        )

    last = len(out)
    sum_col = lambda c: {"f": f"SUM({c}{first}:{c}{last})", "s": "sum"} if last >= first else {"v": 0, "s": "sum"}
    push(
        [
            {"v": "", "s": "sumText"},
            {"v": "Tổng cộng", "s": "sumText"},
            {"v": "", "s": "sumText"},
            {"v": "", "s": "sumText"},
            sum_col("E"),
            {"v": "", "s": "sumText"},
            sum_col("G"),
            {"v": "", "s": "sumText"},
            sum_col("I"),
            {"v": "", "s": "sumText"},
            sum_col("K"),
        ]
    )
    push([])
    push([{"v": "B. Chi phí quản lý", "s": "title"}])
    push([{"v": "STT", "s": "hd"}, {"v": "Chỉ tiêu", "s": "hd"}, {"v": "", "s": "hd"}, {"v": "Số tiền", "s": "hd"}], {"ht": 18})
    merges.append(f"B{len(out)}:C{len(out)}")

    c0 = len(out) + 1
    for i, (ten, _) in enumerate(HDKD_COSTS, start=1):
        val = round2(costs[i - 1]) if costs[i - 1] else ""
        push([{"v": i, "s": "cell"}, {"v": ten, "s": "cell"}, {"v": "", "s": "cell"}, {"v": val, "s": "cellInt"}])
        merges.append(f"B{len(out)}:C{len(out)}")
    push([{"v": "", "s": "sumText"}, {"v": "Tổng cộng", "s": "sumText"}, {"v": "", "s": "sumText"}, {"f": f"SUM(D{c0}:D{len(out)})", "s": "sum"}])
    merges.append(f"B{len(out)}:C{len(out)}")

    return {
        "name": "Bảng kê HĐKD (01-2)",
        "layout": True,
        "rows": out,
        "rowProps": row_props,
        "merges": merges,
        "widths": [6, 48, 10, 11, 15, 11, 15, 11, 15, 11, 15],
        "freeze": f"A{first}",
    }


def _tax_period(tu_ngay: str, den_ngay: str) -> str | None:
    try:
        a = parse_date_flex(tu_ngay)
        b = parse_date_flex(den_ngay)
    except ValueError:
        return None
    if a.day != 1:
        return None
    last_day = calendar.monthrange(b.year, b.month)[1]
    if b.day != last_day:
        return None
    months = (b.year - a.year) * 12 + (b.month - a.month) + 1
    if months == 1:
        return f"Tháng {a.month} năm {a.year}"
    if months == 3 and (a.month - 1) % 3 == 0:
        return f"Quý {(a.month - 1) // 3 + 1} năm {a.year}"
    return None


def _sold_code(tsuat: str) -> str | None:
    t = str(tsuat or "").strip().upper()
    p = pct_of(t)
    if t == "KCT":
        return "26"
    if t == "KKKNT":
        return "32a"
    if p == 0:
        return "29"
    if p == 5:
        return "30"
    if p in (8, 10):
        return "32"
    return None


def _build_gtgt_sheet(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    opts: dict[str, Any],
) -> dict[str, Any]:
    tu = str(opts.get("tuNgay") or "")
    den = str(opts.get("denNgay") or "")
    period = _tax_period(tu, den)
    if not period:
        return {"skip": "Tờ khai 01/GTGT chỉ lập khi chọn trọn 1 tháng hoặc 1 quý"}
    kinds = list(opts.get("kinds") or ["purchase", "sold"])
    if opts.get("adjOnly") or "purchase" not in kinds or ("sold" not in kinds and "sale" not in kinds):
        return {"skip": "Tờ khai 01/GTGT cần tải cả mua vào lẫn bán ra (không bật lọc HĐ thay thế/điều chỉnh/hủy)"}

    dong = lambda r, v: round_vnd(vnd_of(r, v) or 0)
    v23 = 0
    v24 = 0
    no_vat = 0
    flagged: list[dict[str, Any]] = []
    late_signed: list[str] = []

    for r in sort_invoices(rows):
        if r.get("kind") != "purchase" or not counted(r):
            continue
        m = money_of(r)
        if m["khongThue"]:
            no_vat += 1
            continue
        v23 += dong(r, m["cthue"])
        v24 += dong(r, m["thue"])
        risk = evaluate_invoice_risk(
            r,
            _detail_of(details, r),
            company_mst=str(opts.get("mst") or ""),
            company_name=str(opts.get("company") or ""),
            illegal_hits=opts.get("illegal"),
        )
        bad_notes = [t for t in risk["notes"] if re.search(r"tiền mặt – không đủ|không có chữ ký", t)]
        if bad_notes:
            flagged.append({"r": r, "thue": dong(r, m["thue"]), "why": "; ".join(bad_notes)})
        h = _head_of(details, r)
        seller_time = (h.get("seller") or {}).get("time") if h.get("seller") else None
        if seller_time and month_of(seller_time) != month_of(r.get("tdlap")):
            late_signed.append(f"{r.get('khhdon')}-{r.get('shdon')} (lập {date_vn(r.get('tdlap'))}, ký {date_vn(seller_time)})")

    sold = {"26": 0, "29": 0, "30": 0, "31": 0, "32": 0, "33": 0, "32a": 0}
    v8 = 0
    t8 = 0
    unknown: list[str] = []
    for r in sort_invoices(rows):
        if r.get("kind") not in ("sold", "sale") or not counted(r):
            continue
        rates = rates_of(r)
        if not rates:
            unknown.append(f"{r.get('khhdon')}-{r.get('shdon')}")
            continue
        for x in rates:
            code = _sold_code(x.get("tsuat") or "")
            gt = dong(r, x.get("thtien"))
            th = dong(r, x.get("tthue"))
            if not code:
                unknown.append(f"{r.get('khhdon')}-{r.get('shdon')} ({x.get('tsuat')})")
                continue
            sold[code] += gt
            if code == "30":
                sold["31"] += th
            elif code == "32":
                sold["33"] += th
                if pct_of(x.get("tsuat")) == 8:
                    v8 += gt
                    t8 += th

    out: list[list[Any]] = []
    row_props: dict[int, dict[str, Any]] = {}
    merges: list[str] = []
    ref: dict[str, str] = {}

    def push(cells: list[Any], props: dict[str, Any] | None = None) -> int:
        if props:
            row_props[len(out)] = props
        out.append(cells)
        return len(out)

    IN = lambda v: {"v": v, "s": "chgInt"}
    N_cell = lambda v: {"v": round2(v), "s": "cellInt"}
    F_cell = lambda f: {"f": f, "s": "sum"}
    C_cell = lambda code: {"v": f"[{code}]", "s": "cell"}
    T_cell = lambda v, s="cell": {"v": v, "s": s}

    def line(stt: str, ten: str, v_code: str | None = None, val: Any = None, t_code: str | None = None, tax: Any = None, head: bool = False) -> None:
        n = len(out) + 1
        st = "sumText" if head else "cell"
        cells = [
            T_cell(stt, st),
            T_cell(ten, st),
            C_cell(v_code) if v_code else T_cell("", st),
            val if val is not None else T_cell("", st),
            C_cell(t_code) if t_code else T_cell("", st),
            tax if tax is not None else T_cell("", st),
        ]
        if v_code:
            ref[v_code] = f"D{n}"
        if t_code:
            ref[t_code] = f"F{n}"
        push(cells)

    push([T_cell("TỜ KHAI THUẾ GIÁ TRỊ GIA TĂNG (Mẫu số 01/GTGT) – BẢN THAM KHẢO", "big")], {"ht": 20})
    push(["(Áp dụng đối với người nộp thuế tính thuế theo phương pháp khấu trừ có hoạt động sản xuất kinh doanh)"])
    push([T_cell("Lập tự động từ hóa đơn trên hoadondientu để đối chiếu trước khi nhập HTKK / eTax. Ô vàng: kế toán điền hoặc kiểm tra lại.", "note")])
    if opts.get("stopped"):
        push([T_cell("THIẾU DỮ LIỆU: đã bấm Dừng giữa chừng – số liệu dưới đây chưa đủ, hãy tải lại trước khi dùng.", "gone")])
    push([])
    push(["[01a] Tên hoạt động sản xuất kinh doanh: Hoạt động sản xuất kinh doanh thông thường"])
    push([f"[01b] Kỳ tính thuế: {period} (từ ngày {tu} đến ngày {den})"])
    push(["[02] Lần đầu: X        [03] Bổ sung lần thứ:"])
    push([f"[04] Tên người nộp thuế: {opts.get('company') or ''}"])
    push([f"[05] Mã số thuế: {opts.get('mst') or ''}"])
    push([])
    push([T_cell("STT", "hd"), T_cell("Chỉ tiêu", "hd"), T_cell("", "hd"), T_cell("Giá trị hàng hóa, dịch vụ (chưa có thuế GTGT)", "hd"), T_cell("", "hd"), T_cell("Thuế giá trị gia tăng", "hd")], {"ht": 30})
    merges.extend([f"B{len(out)}:C{len(out)}", f"D{len(out)}:E{len(out)}"])

    line("A", 'Không phát sinh hoạt động mua, bán trong kỳ (đánh dấu "X")', "21", IN(""))
    line("B", "Thuế giá trị gia tăng còn được khấu trừ kỳ trước chuyển sang", None, None, "22", IN(0))
    line("C", "Kê khai thuế giá trị gia tăng phải nộp ngân sách nhà nước", head=True)
    line("I", "Hàng hoá, dịch vụ mua vào trong kỳ", head=True)
    line("1", "Giá trị và thuế giá trị gia tăng của hàng hóa, dịch vụ mua vào", "23", N_cell(v23), "24", N_cell(v24))
    line("", "Trong đó: hàng hóa, dịch vụ nhập khẩu", "23a", IN(0), "24a", IN(0))
    line("2", "Thuế giá trị gia tăng của hàng hóa, dịch vụ mua vào được khấu trừ kỳ này", None, None, "25", F_cell("__25__"))
    line("II", "Hàng hoá, dịch vụ bán ra trong kỳ", head=True)
    line("1", "Hàng hóa, dịch vụ bán ra không chịu thuế giá trị gia tăng", "26", N_cell(sold["26"]))
    line("2", "Hàng hóa, dịch vụ bán ra chịu thuế giá trị gia tăng ([27]=[29]+[30]+[32]+[32a]; [28]=[31]+[33])", "27", F_cell("__27__"), "28", F_cell("__28__"))
    line("a", "Hàng hoá, dịch vụ bán ra chịu thuế suất 0%", "29", N_cell(sold["29"]))
    line("b", "Hàng hoá, dịch vụ bán ra chịu thuế suất 5%", "30", N_cell(sold["30"]), "31", N_cell(sold["31"]))
    line("c", "Hàng hoá, dịch vụ bán ra chịu thuế suất 10% (gồm hàng được giảm còn 8%)", "32", N_cell(sold["32"]), "33", N_cell(sold["33"]))
    line("d", "Hàng hoá, dịch vụ bán ra không phải kê khai, tính nộp thuế GTGT", "32a", N_cell(sold["32a"]))
    line("3", "Tổng doanh thu và thuế giá trị gia tăng của hàng hóa, dịch vụ bán ra ([34]=[26]+[27]; [35]=[28])", "34", F_cell("__34__"), "35", F_cell("__35__"))
    line("III", "Thuế giá trị gia tăng phát sinh trong kỳ ([36]=[35]-[25])", None, None, "36", F_cell("__36__"))
    line("IV", "Điều chỉnh tăng, giảm thuế giá trị gia tăng còn được khấu trừ của các kỳ trước", head=True)
    line("1", "Điều chỉnh giảm", None, None, "37", IN(0))
    line("2", "Điều chỉnh tăng", None, None, "38", IN(0))
    line("V", "Thuế giá trị gia tăng nhận bàn giao được khấu trừ trong kỳ", None, None, "39a", IN(0))
    line("VI", "Xác định nghĩa vụ thuế giá trị gia tăng phải nộp trong kỳ", head=True)
    line("1", "Thuế GTGT phải nộp của hoạt động sản xuất kinh doanh trong kỳ ([40a]=([36]-[22]+[37]-[38]-[39a]) ≥ 0)", None, None, "40a", F_cell("__40a__"))
    line("2", "Thuế GTGT mua vào của dự án đầu tư được bù trừ với thuế GTGT phải nộp cùng kỳ", None, None, "40b", IN(0))
    line("3", "Thuế giá trị gia tăng còn phải nộp trong kỳ ([40]=[40a]-[40b])", None, None, "40", F_cell("__40__"))
    line("4", "Thuế GTGT chưa khấu trừ hết kỳ này ([41]=([36]-[22]+[37]-[38]-[39a]) < 0)", None, None, "41", F_cell("__41__"))
    line("4.1", "Thuế giá trị gia tăng đề nghị hoàn ([42] ≤ [41])", None, None, "42", IN(0))
    line("4.2", "Thuế giá trị gia tăng còn được khấu trừ chuyển kỳ sau ([43]=[41]-[42])", None, None, "43", F_cell("__43__"))

    push([])
    push([T_cell("Ghi chú đối chiếu", "title")])
    ex_n = push(
        [
            T_cell("", "cell"),
            T_cell("Thuế của hóa đơn mua vào đề xuất KHÔNG khấu trừ (đã trừ khỏi [25]; sửa số nếu kế toán quyết khác)", "cell"),
            T_cell("", "cell"),
            T_cell("", "cell"),
            T_cell("", "cell"),
            IN(round2(sum(x["thue"] for x in flagged))),
        ]
    )
    for x in flagged:
        push(["", f"   {x['r'].get('khhdon')}-{x['r'].get('shdon')} · {x['r'].get('nbten')}: {x['why']}", "", "", "", N_cell(x["thue"])])
    push(["", f"Trong [32], [33]: hàng bán ra được giảm thuế còn 8% – doanh thu {fmt_vnd(v8)}, thuế {fmt_vnd(t8)} (chi tiết ở sheet Phụ lục giảm thuế GTGT)"])
    if late_signed:
        push(["", f"Hóa đơn mua vào ký số khác tháng lập: {', '.join(late_signed)}"])
    if no_vat:
        push(["", f"{no_vat} hóa đơn mua vào không có thuế GTGT (hóa đơn bán hàng) không tính vào [23], [24]"])
    if unknown:
        push(["", T_cell(f"Hóa đơn bán ra chưa xếp được chỉ tiêu: {', '.join(unknown)}", "chg")])

    net = f"({ref['36']}-{ref['22']}+{ref['37']}-{ref['38']}-{ref['39a']})"
    formulas = {
        "__25__": f"{ref['24']}-F{ex_n}",
        "__27__": f"{ref['29']}+{ref['30']}+{ref['32']}+{ref['32a']}",
        "__28__": f"{ref['31']}+{ref['33']}",
        "__34__": f"{ref['26']}+{ref['27']}",
        "__35__": f"{ref['28']}",
        "__36__": f"{ref['35']}-{ref['25']}",
        "__40a__": f"MAX(0,{net})",
        "__40__": f"{ref['40a']}-{ref['40b']}",
        "__41__": f"MAX(0,-{net})",
        "__43__": f"{ref['41']}-{ref['42']}",
    }
    for row in out:
        for cell in row:
            if isinstance(cell, dict) and cell.get("f") in formulas:
                cell["f"] = formulas[cell["f"]]

    return {
        "name": "Tờ khai 01GTGT (tham khảo)",
        "layout": True,
        "rows": out,
        "rowProps": row_props,
        "merges": merges,
        "widths": [6, 70, 7, 18, 7, 18],
    }


def build_sheets(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    opts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lắp ráp đầy đủ tối đa 11 sheet kế toán theo đúng thứ tự & nghiệp vụ của `report.js`."""
    cfg = dict(opts or {})
    entity_type = str(cfg.get("entityType") or "DN").upper()
    want_default = {
        "reduction": True,
        "risk": True,
        "seller": True,
        "adjust": True,
        "hdkd": entity_type == "HKD",
        "gtgt": entity_type != "HKD",
    }
    want = {**want_default, **(cfg.get("sheets") or {})}

    with_pdf = bool(cfg.get("withPdf", False))
    with_lines = bool(cfg.get("withLines", True))
    illegal_hits = cfg.get("illegal")

    purchase_rows = [r for r in rows if r.get("kind") == "purchase"]
    sold_rows = [r for r in rows if r.get("kind") in ("sold", "sale")]

    sheets: list[dict[str, Any]] = []
    notes: list[str] = []

    # Sheet 1–3: Danh sách hóa đơn (Toàn bộ, Mua vào, Bán ra)
    sheets.append(_build_invoice_sheet("DS hóa đơn", rows, details, with_pdf=with_pdf, mst_check=want["seller"], illegal_hits=illegal_hits))
    if purchase_rows or not sold_rows:
        sheets.append(_build_invoice_sheet("DS HĐ mua vào", purchase_rows, details, with_pdf=with_pdf, mst_check=want["seller"], illegal_hits=illegal_hits))
    if sold_rows or not purchase_rows:
        sheets.append(_build_invoice_sheet("DS HĐ bán ra", sold_rows, details, with_pdf=with_pdf, mst_check=want["seller"], illegal_hits=illegal_hits))

    # Sheet 4–6: Chi tiết sản phẩm (Toàn bộ, Mua vào, Bán ra)
    if with_lines:
        sheets.append(_build_lines_sheet(rows, details, "Chi tiết sản phẩm"))
        if purchase_rows or not sold_rows:
            sheets.append(_build_lines_sheet(purchase_rows, details, "Chi tiết SP mua vào"))
        if sold_rows or not purchase_rows:
            sheets.append(_build_lines_sheet(sold_rows, details, "Chi tiết SP bán ra"))

    # Sheet 7: Kiểm tra rủi ro HĐ
    if want["risk"]:
        sheets.append(_build_risk_sheet(rows, details, cfg))

    # Sheet 8: HĐ thay thế, điều chỉnh
    if want["adjust"]:
        adj_sheet = _build_adjust_sheet(rows, details, cfg)
        if adj_sheet:
            sheets.append(adj_sheet)

    # Sheet 9: Phụ lục giảm thuế GTGT
    if want["reduction"]:
        sheets.append(_build_reduction_sheet(rows, details))

    # Sheet 10: Bảng kê HĐKD (01-2) cho HKD
    if want["hdkd"]:
        hdkd = _build_hdkd_sheet(rows, details, cfg)
        if hdkd:
            sheets.append(hdkd)

    # Sheet 11: Tờ khai 01/GTGT cho DN
    if want["gtgt"]:
        gtgt = _build_gtgt_sheet(rows, details, cfg)
        if gtgt.get("skip"):
            notes.append(str(gtgt["skip"]))
        else:
            sheets.append(gtgt)

    return {"sheets": sheets, "notes": notes}


def build_excel_filename(
    mst: str,
    from_date: str,
    to_date: str,
    *,
    kinds: list[str] | None = None,
    with_lines: bool = True,
) -> str:
    """Tên file Excel chuẩn theo đặc tả: `<MST>_<BangKeChiTiet|BangKe>_<MuaVao-BanRa>_<tuNgay>_<denNgay>.xlsx`."""
    norm_mst = re.sub(r"[^0-9A-Za-z-]", "", str(mst or "MST"))
    kind_set = set(kinds or ["purchase"])
    has_p = "purchase" in kind_set
    has_s = ("sold" in kind_set) or ("sale" in kind_set)
    if has_p and has_s:
        kind_tag = "MuaVao-BanRa"
    elif has_s:
        kind_tag = "BanRa"
    else:
        kind_tag = "MuaVao"
    prefix = "BangKeChiTiet" if with_lines else "BangKe"
    d_from = re.sub(r"[/\\:\s]+", "-", str(from_date or ""))
    d_to = re.sub(r"[/\\:\s]+", "-", str(to_date or ""))
    return f"{norm_mst}_{prefix}_{kind_tag}_{d_from}_{d_to}.xlsx"


# ---------------------------------------------------------------------------
# Ghi ra tệp `.xlsx` bằng `openpyxl` (hoặc bộ ghi OpenXML chuẩn thuần stdlib)
# ---------------------------------------------------------------------------


def _write_with_openpyxl(sheets: list[dict[str, Any]], output_path: Path) -> None:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    thin = Side(border_style="thin", color="D1D5DB")
    border_all = Border(left=thin, right=thin, top=thin, bottom=thin)
    fills = {
        "hd": PatternFill("solid", fgColor="1E3A5F"),
        "ok": PatternFill("solid", fgColor="DCFCE7"),
        "warn": PatternFill("solid", fgColor="FEF3C7"),
        "bad": PatternFill("solid", fgColor="FEE2E2"),
        "chg": PatternFill("solid", fgColor="FEF08A"),
        "new": PatternFill("solid", fgColor="DCFCE7"),
        "gone": PatternFill("solid", fgColor="FEE2E2"),
        "out": PatternFill("solid", fgColor="FFEDD5"),
        "sum": PatternFill("solid", fgColor="F1F5F9"),
    }
    font_hd = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_big = Font(name="Calibri", size=13, bold=True, color="0F172A")
    font_note = Font(name="Calibri", size=9.5, italic=True, color="475569")
    font_cell = Font(name="Calibri", size=10, color="0F172A")

    for spec in sheets:
        ws = wb.create_sheet(title=str(spec["name"])[:31])

        if spec.get("layout"):
            for r_idx, row in enumerate(spec.get("rows") or [], start=1):
                props = (spec.get("rowProps") or {}).get(r_idx - 1)
                if props:
                    if props.get("ht"):
                        ws.row_dimensions[r_idx].height = float(props["ht"])
                    if props.get("hidden"):
                        ws.row_dimensions[r_idx].hidden = True
                for c_idx, raw_cell in enumerate(row, start=1):
                    if raw_cell is None:
                        continue
                    cell = ws.cell(row=r_idx, column=c_idx)
                    if isinstance(raw_cell, dict):
                        if "f" in raw_cell:
                            cell.value = f"={raw_cell['f']}"
                        else:
                            cell.value = raw_cell.get("v", "")
                        style_key = str(raw_cell.get("s") or "")
                        if style_key == "big":
                            cell.font = font_big
                        elif style_key == "title":
                            cell.font = font_bold
                        elif style_key == "note":
                            cell.font = font_note
                        elif style_key in ("hd", "head"):
                            cell.font = font_hd
                            cell.fill = fills["hd"]
                            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                            cell.border = border_all
                        elif style_key.startswith("sum"):
                            cell.font = font_bold
                            cell.fill = fills["sum"]
                            cell.border = border_all
                            if style_key == "sum":
                                cell.number_format = "#,##0"
                        else:
                            cell.font = font_cell
                            cell.border = border_all
                            for tag in ("chg", "new", "gone", "out"):
                                if style_key.startswith(tag):
                                    cell.fill = fills[tag]
                                    break
                            if style_key.endswith("Int") or style_key == "int":
                                cell.number_format = "#,##0"
                            elif style_key.endswith("Dec") or style_key == "dec":
                                cell.number_format = "#,##0.00"
                    else:
                        cell.value = raw_cell
                        cell.font = font_cell

            for m_range in spec.get("merges") or []:
                ws.merge_cells(m_range)
            for idx, w in enumerate(spec.get("widths") or [], start=1):
                ws.column_dimensions[_oxl_col_letter(idx)].width = float(w)
            if spec.get("freeze"):
                ws.freeze_panes = spec["freeze"]
            continue

        # Bảng dạng cột chuẩn
        cols = spec.get("columns") or []
        for c_idx, col in enumerate(cols, start=1):
            c = ws.cell(row=1, column=c_idx, value=col["header"])
            c.font = font_hd
            c.fill = fills["hd"]
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = border_all
            ws.column_dimensions[_oxl_col_letter(c_idx)].width = float(col.get("width") or 14)
        ws.row_dimensions[1].height = 24
        ws.freeze_panes = "A2"

        rows_data = spec.get("rows") or []
        has_total = bool(spec.get("totalRow"))
        for r_idx, row in enumerate(rows_data, start=2):
            is_tot = has_total and (r_idx == len(rows_data) + 1)
            for c_idx, val in enumerate(row, start=1):
                col = cols[c_idx - 1] if c_idx - 1 < len(cols) else {}
                c = ws.cell(row=r_idx, column=c_idx)
                if isinstance(val, dict) and "link" in val:
                    c.value = val["link"]
                    c.hyperlink = val["link"]
                else:
                    c.value = "" if val is None else val
                c.font = font_bold if is_tot else font_cell
                c.border = border_all
                if is_tot:
                    c.fill = fills["sum"]
                elif col.get("fills") and isinstance(val, str) and val in col["fills"]:
                    fill_key = col["fills"][val]
                    if fill_key in fills:
                        c.fill = fills[fill_key]
                col_type = col.get("type")
                if isinstance(c.value, (int, float)):
                    if col_type == T_DEC2:
                        c.number_format = "#,##0.00"
                    elif col_type == T_INT:
                        c.number_format = "#,##0"
                    elif col_type == T_NUM:
                        c.number_format = "#,##0.##"

    wb.save(str(output_path))


def _write_stdlib_xlsx(sheets: list[dict[str, Any]], output_path: Path) -> None:
    """Bộ ghi OpenXML `.xlsx` chuẩn thuần Python khi `openpyxl` chưa được cài (đảm bảo kiểm thử 100% ở mọi nơi)."""

    def cell_xml(ref: str, val: Any, num_fmt_style: int = 0) -> str:
        if val is None or val == "":
            return ""
        if isinstance(val, dict):
            if "f" in val:
                return f'<c r="{ref}" s="{num_fmt_style}"><f>{xml_escape(str(val["f"]))}</f></c>'
            if "link" in val:
                val = val["link"]
            else:
                val = val.get("v", "")
        if val is None or val == "":
            return ""
        if isinstance(val, bool):
            return f'<c r="{ref}" t="b"><v>{1 if val else 0}</v></c>'
        if isinstance(val, (int, float)):
            return f'<c r="{ref}" s="{num_fmt_style}"><v>{val}</v></c>'
        return f'<c r="{ref}" t="inlineStr" s="{num_fmt_style}"><is><t>{xml_escape(str(val))}</t></is></c>'

    sheet_entries: list[tuple[str, str]] = []
    for idx, spec in enumerate(sheets, start=1):
        name = str(spec["name"])[:31]
        rows_xml: list[str] = []
        merges: list[str] = list(spec.get("merges") or [])

        if spec.get("layout"):
            for r_i, row in enumerate(spec.get("rows") or [], start=1):
                props = (spec.get("rowProps") or {}).get(r_i - 1) or {}
                attrs = f' r="{r_i}"'
                if props.get("ht"):
                    attrs += f' ht="{props["ht"]}" customHeight="1"'
                if props.get("hidden"):
                    attrs += ' hidden="1"'
                c_parts = []
                for c_i, raw in enumerate(row):
                    if raw is None:
                        continue
                    ref = f"{_col_letter(c_i)}{r_i}"
                    c_str = cell_xml(ref, raw)
                    if c_str:
                        c_parts.append(c_str)
                rows_xml.append(f"<row{attrs}>{''.join(c_parts)}</row>")
        else:
            cols = spec.get("columns") or []
            hdr_cells = [cell_xml(f"{_col_letter(c_i)}1", col["header"], 1) for c_i, col in enumerate(cols)]
            rows_xml.append(f'<row r="1">{"".join(hdr_cells)}</row>')
            for r_offset, row in enumerate(spec.get("rows") or [], start=2):
                c_parts = []
                for c_i, val in enumerate(row):
                    ref = f"{_col_letter(c_i)}{r_offset}"
                    col_t = cols[c_i].get("type") if c_i < len(cols) else ""
                    s_id = 3 if col_t == T_DEC2 else (2 if col_t == T_INT else 0)
                    c_str = cell_xml(ref, val, s_id)
                    if c_str:
                        c_parts.append(c_str)
                rows_xml.append(f'<row r="{r_offset}">{"".join(c_parts)}</row>')

        merge_xml = ""
        if merges:
            m_tags = "".join(f'<mergeCell ref="{xml_escape(m)}"/>' for m in merges)
            merge_xml = f'<mergeCells count="{len(merges)}">{m_tags}</mergeCells>'

        ws_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(rows_xml)}</sheetData>"
            f"{merge_xml}"
            "</worksheet>"
        )
        sheet_entries.append((name, ws_xml))

    wb_sheets_xml = "".join(
        f'<sheet name="{xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheet_entries, start=1)
    )
    wb_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{wb_sheets_xml}</sheets></workbook>"
    )
    wb_rels_items = "".join(
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheet_entries) + 1)
    ) + '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{wb_rels_items}</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheet_entries) + 1)
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f"{overrides}</Types>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2"><font><sz val="10"/><name val="Calibri"/></font><font><b/><sz val="10"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="4">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        "</cellXfs></styleSheet>"
    )

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", wb_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        for i, (_, ws_xml) in enumerate(sheet_entries, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", ws_xml)


def export_hddt_workbook(
    rows: list[dict[str, Any]],
    details: dict[str, dict[str, Any]],
    output_path: str | Path,
    *,
    opts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Xuất tệp Excel kế toán chuyên sâu lên tới 11 sheet ra ổ cứng và trả siêu dữ liệu chi tiết."""
    built = build_sheets(rows, details, opts)
    sheets = built["sheets"]
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    if openpyxl is not None:
        _write_with_openpyxl(sheets, out_file)
        engine = "openpyxl"
    else:
        _write_stdlib_xlsx(sheets, out_file)
        engine = "stdlib-openxml"

    return {
        "ok": True,
        "outputPath": str(out_file),
        "sheetCount": len(sheets),
        "sheetNames": [s["name"] for s in sheets],
        "notes": built["notes"],
        "engine": engine,
    }
