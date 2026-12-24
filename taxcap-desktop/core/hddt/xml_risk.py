"""Bộ phân tích XML gốc an toàn (chống XXE), nghiệp vụ kế toán 4 tầng, định khoản 1111/331,
soi lệch JSON vs XML, đánh giá rủi ro 3 màu (Xanh / Vàng / Đỏ) và lập kế hoạch đồng bộ 2 bước.

Bảo toàn 100% quy tắc kế toán từ `content/hddt/hddt-api.js` và `content/hddt/report.js`,
đồng thời nâng cấp kiểm tra chéo JSON cổng Thuế với tệp XML gốc (độc quyền TaxCap Desktop).
"""

from __future__ import annotations

import base64
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.hddt.client import normalize_invoice_key

# Múi giờ Việt Nam UTC+7 (tdlap trên cổng HĐĐT là UTC, vd 2026-09-29T17:00:00Z = 30/09 giờ VN)
VN_TZ = timezone(timedelta(hours=7))

KINDS_LABEL = {
    "purchase": "Mua vào",
    "sold": "Bán ra",
    "sale": "Bán ra",
}

FORMS_LABEL = {
    "hddt": "HĐĐT",
    "pos": "Máy tính tiền",
    "mtt": "Máy tính tiền",
}

TTHAI_LABEL = {
    1: "Hóa đơn mới",
    2: "Hóa đơn thay thế",
    3: "Hóa đơn điều chỉnh",
    4: "Hóa đơn đã bị thay thế",
    5: "Hóa đơn đã bị điều chỉnh",
    6: "Hóa đơn đã bị hủy",
}

TTXLY_LABEL = {
    0: "Tổng cục Thuế đã nhận",
    1: "Đang tiến hành kiểm tra điều kiện cấp mã",
    2: "CQT từ chối hóa đơn theo từng lần phát sinh",
    3: "Hóa đơn đủ điều kiện lập hóa đơn",
    4: "Hóa đơn không đủ điều kiện cấp mã",
    5: "Đã cấp mã hóa đơn",
    6: "Tổng cục thuế đã nhận không mã",
    7: "Đã kiểm tra định kỳ HĐĐT không có mã",
    8: "Tổng cục thuế đã nhận hóa đơn có mã khởi tạo từ máy tính tiền",
}

TCHAT_LABEL = {
    1: "Hàng hóa, dịch vụ",
    2: "Khuyến mại",
    3: "Chiết khấu thương mại",
    4: "Ghi chú, diễn giải",
}

FEE_NAMES = {
    "OtherTaxes": "Thuế, phí khác",
    "OtherFees": "Phí khác",
}

KXD = "Không xác định"

OK = 0
WARN = 1
BAD = 2
RISK_LEVEL_TEXT = ("Hợp lệ", "Lưu ý", "Cảnh báo")
RISK_LEVEL_KEY = ("green", "yellow", "red")

# Chống XXE: chặn tuyệt đối <!DOCTYPE và <!ENTITY trước khi đưa vào trình phân tích XML
_XXE_FORBIDDEN_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

# Danh sách nhà cung cấp HĐĐT (từ hddt-api.js)
PROVIDERS: list[tuple[str, str, re.Pattern[str], str]] = [
    ("MISA meInvoice", "misa", re.compile(r"meinvoice|misa", re.I), "https://www.meinvoice.vn/tra-cuu/"),
    ("Viettel S-Invoice", "viettel", re.compile(r"sinvoice|viettel", re.I), "https://vinvoice.viettel.vn/utilities/invoice-search"),
    ("VNPT Invoice", "vnpt", re.compile(r"vnpt", re.I), "https://portaltool-miennam.vnpt-invoice.com.vn/"),
    ("BKAV eHoadon", "bkav", re.compile(r"bkav|ehoadon", re.I), "https://van.ehoadon.vn/TCHD"),
    ("FPT eInvoice", "fpt", re.compile(r"fpt", re.I), "https://tracuuhoadon.fpt.com.vn/"),
    ("SoftDreams EasyInvoice", "easyinvoice", re.compile(r"easyinvoice|softdreams", re.I), "https://easyinvoice.vn/tra-cuu-hoa-don/"),
    ("Thái Sơn E-Invoice", "thaison", re.compile(r"thaison|einvoice\.vn", re.I), "https://einvoice.vn/tra-cuu"),
    ("M-Invoice", "minvoice", re.compile(r"minvoice", re.I), "https://tracuuhoadon.minvoice.com.vn/"),
    ("CyberBill", "cyberbill", re.compile(r"cyberbill|cyberlotus", re.I), "https://tracuuhoadon.cyberbill.vn/"),
    ("MatBao Invoice", "matbao", re.compile(r"matbao", re.I), "https://matbao.in/tra-cuu-hoa-don/"),
    ("Fast e-Invoice", "fast", re.compile(r"fast", re.I), "https://einvoice.fast.com.vn/"),
    ("NewCA / Cyber", "newca", re.compile(r"newca", re.I), "https://tracuuhoadon.newca.vn/"),
]

_ABBR_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bCONG TY\b"), "CTY"),
    (re.compile(r"\bTRACH NHIEM HUU HAN\b"), "TNHH"),
    (re.compile(r"\bCO PHAN\b"), "CP"),
    (re.compile(r"\bMOT THANH VIEN\b"), "MTV"),
    (re.compile(r"\bDOANH NGHIEP TU NHAN\b"), "DNTN"),
    (re.compile(r"\bCHI NHANH\b"), "CN"),
    (re.compile(r"\bTHUONG MAI\b"), "TM"),
    (re.compile(r"\bDICH VU\b"), "DV"),
    (re.compile(r"\bXUAT NHAP KHAU\b"), "XNK"),
    (re.compile(r"\bSAN XUAT\b"), "SX"),
    (re.compile(r"\bVIET ?NAM\b"), "VN"),
]


# ---------------------------------------------------------------------------
# Hàm tiện ích thời gian, số học & chuẩn hóa chuỗi (khớp 100% report.js)
# ---------------------------------------------------------------------------


def _parse_iso_vn(iso: str | None) -> datetime | None:
    text = str(iso or "").strip()
    if not text:
        return None
    # Hỗ trợ dạng YYYY-MM-DD
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=VN_TZ)
        except ValueError:
            return None
    # Hỗ trợ dạng DD/MM/YYYY
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        try:
            return datetime.strptime(text, "%d/%m/%Y").replace(tzinfo=VN_TZ)
        except ValueError:
            return None
    norm = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=VN_TZ)
        return dt.astimezone(VN_TZ)
    except ValueError:
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
        if m:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=VN_TZ)
        return None


def date_vn(iso: str | None) -> str:
    dt = _parse_iso_vn(iso)
    if dt is None:
        return ""
    return f"{dt.day:02d}/{dt.month:02d}/{dt.year:04d}"


def date_key(iso: str | None) -> str:
    dt = _parse_iso_vn(iso)
    if dt is None:
        return ""
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"


def month_of(iso: str | None) -> int | None:
    dt = _parse_iso_vn(iso)
    if dt is None:
        return None
    return dt.year * 12 + (dt.month - 1)


def round2(n: float | int) -> float:
    return math.floor(float(n) * 100.0 + 0.5) / 100.0 if n >= 0 else -math.floor(abs(float(n)) * 100.0 + 0.5) / 100.0


def round_vnd(v: float | int) -> int:
    """Làm tròn đối xứng cho số âm như JS `Math.sign(v) * Math.round(Math.abs(v))`."""
    f = float(v)
    if f == 0:
        return 0
    sign = 1 if f > 0 else -1
    return sign * int(math.floor(abs(f) + 0.5))


def fmt_vnd(n: float | int) -> str:
    val = round_vnd(n)
    return f"{val:,}".replace(",", ".")


def base10(mst: str | None) -> str:
    return str(mst or "").strip()[:10]


def plain_text(s: str | None) -> str:
    raw = unicodedata.normalize("NFD", str(s or ""))
    no_marks = "".join(ch for ch in raw if unicodedata.category(ch) != "Mn")
    no_marks = no_marks.replace("đ", "D").replace("Đ", "D").upper()
    cleaned = re.sub(r"[^A-Z0-9]+", " ", no_marks).strip()
    for pattern, repl in _ABBR_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def _to_float_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return None if math.isnan(val) else float(val)
    text = str(val).strip().replace(" ", "")
    if not text:
        return None
    # Chuẩn XML/JSON luôn dùng dấu chấm thập phân
    try:
        return float(text)
    except ValueError:
        try:
            return float(text.replace(".", "").replace(",", "."))
        except ValueError:
            return None


def kind_order(k: str | None) -> int:
    if k == "purchase":
        return 1
    if k in ("sold", "sale"):
        return 2
    return 3


def get_last4(shdon: Any) -> int:
    s = str(shdon if shdon is not None else "").strip()
    if not s:
        return 0
    s4 = s[-4:] if len(s) >= 4 else s.zfill(4)
    try:
        return int(s4, 10)
    except ValueError:
        digits = re.sub(r"\D+", "", s4)
        return int(digits, 10) if digits else 0


def invoice_sort_key(r: dict[str, Any]) -> tuple[str, int, int, float, str, str]:
    """Khóa sắp xếp kế toán 4 tầng giống 100% `compareInvoices` trong `report.js`."""
    shdon_raw = r.get("shdon")
    try:
        full_num = float(str(shdon_raw).strip()) if shdon_raw not in (None, "") else 0.0
    except ValueError:
        full_num = 0.0
    return (
        date_key(r.get("tdlap")),
        kind_order(r.get("kind")),
        get_last4(shdon_raw),
        full_num,
        str(r.get("khhdon") or ""),
        str(r.get("khmshdon") or ""),
    )


def sort_invoices(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=invoice_sort_key)


def money_of(r: dict[str, Any]) -> dict[str, Any]:
    """Tính tiền chưa thuế / thuế / phí / tổng (xử lý chuẩn HĐ bán hàng mẫu 2 không có thuế GTGT)."""
    phi = _to_float_or_none(r.get("tgtphi")) or 0.0
    cthue = _to_float_or_none(r.get("tgtcthue"))
    thue = _to_float_or_none(r.get("tgtthue"))
    tong = _to_float_or_none(r.get("tgtttbso"))
    if cthue is None and thue is None and tong is not None:
        return {
            "cthue": round2(tong - phi),
            "thue": 0.0,
            "phi": phi,
            "tong": tong,
            "khongThue": True,
        }
    return {
        "cthue": cthue,
        "thue": thue,
        "phi": phi,
        "tong": tong,
        "khongThue": False,
    }


def is_foreign(r: dict[str, Any]) -> bool:
    dvtte = str(r.get("dvtte") or "VND").strip().upper()
    tgia = _to_float_or_none(r.get("tgia"))
    return bool(dvtte and dvtte != "VND" and tgia)


def vnd_of(r: dict[str, Any], val: float | None) -> float | None:
    if val is None:
        return None
    if is_foreign(r):
        tgia = _to_float_or_none(r.get("tgia")) or 1.0
        return float(round_vnd(val * tgia))
    return float(val)


def counted(r: dict[str, Any]) -> bool:
    tthai = int(r.get("tthai") or 0)
    if tthai in (4, 6):
        return False
    return _to_float_or_none(r.get("tgtcthue")) is not None or _to_float_or_none(r.get("tgtttbso")) is not None


def pct_of(s: Any) -> float | None:
    m = re.match(r"^(\d+(?:[.,]\d+)?)\s*%$", str(s if s is not None else "").strip())
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


def pct_name(s: Any) -> str:
    p = pct_of(s)
    if p is None:
        return str(s or "")
    if p == int(p):
        return f"{int(p)}%"
    return f"{p}%"


def guess_rate(m: dict[str, Any]) -> str:
    cthue = m.get("cthue")
    thue = m.get("thue")
    if not cthue or not thue:
        return KXD
    p = (float(thue) / float(cthue)) * 100.0
    for candidate in (5, 8, 10):
        if abs(p - candidate) < 0.05:
            return f"{candidate}%"
    return KXD


def rates_of(r: dict[str, Any]) -> list[dict[str, Any]]:
    raw_rates = r.get("rates") or r.get("thttltsuat") or []
    out: list[dict[str, Any]] = []
    for x in raw_rates:
        if not isinstance(x, dict):
            continue
        thtien = _to_float_or_none(x.get("thtien"))
        tthue = _to_float_or_none(x.get("tthue"))
        if thtien or tthue:
            out.append(
                {
                    "tsuat": pct_name(x.get("tsuat")),
                    "thtien": thtien,
                    "tthue": tthue,
                }
            )
    if out:
        return out
    m = money_of(r)
    g = KXD if m["khongThue"] else guess_rate(m)
    if g == KXD:
        return []
    return [{"tsuat": g, "thtien": m["cthue"], "tthue": m["thue"]}]


def ref_key(x: dict[str, Any] | None) -> str:
    if not x:
        return ""
    nbmst = str(x.get("nbmst") or "")
    khmshdon_raw = x.get("khmshdon")
    try:
        khm = str(int(str(khmshdon_raw))) if khmshdon_raw not in (None, "") else ""
    except ValueError:
        khm = str(khmshdon_raw or "")
    khh = str(x.get("khhdon") or "").upper()
    sh_raw = x.get("shdon")
    try:
        sh = str(int(str(sh_raw))) if sh_raw not in (None, "") else ""
    except ValueError:
        sh = str(sh_raw or "")
    return f"{nbmst}|{khm}|{khh}|{sh}"


def is_adjusting(r: dict[str, Any]) -> bool:
    tthai = int(r.get("tthai") or 0)
    return tthai in (2, 3) and bool(r.get("gocRef") or r.get("hdg"))


# ---------------------------------------------------------------------------
# Định khoản Tài khoản Có cho Hóa đơn Mua vào (1111 vs 331)
# ---------------------------------------------------------------------------


def get_purchase_account_map(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Quy tắc định khoản chuẩn kế toán từ `report.js`:
    - Mặc định `1111` (tiền mặt).
    - `331` (phải trả người bán) nếu 1 hóa đơn >= 5.000.000đ HOẶC tổng các hóa đơn hiệu lực
      cùng 1 nhà cung cấp trong cùng 1 ngày >= 5.000.000đ.
    """
    daily_totals: dict[str, float] = {}
    for r in rows:
        tthai = int(r.get("tthai") or 0)
        if tthai in (4, 6):
            continue
        s_key = str(r.get("nbmst") or r.get("nbten") or "").strip().upper()
        d_key = date_key(r.get("tdlap"))
        if not s_key or not d_key:
            continue
        m = money_of(r)
        amt = vnd_of(r, m["tong"]) if m["tong"] is not None else 0.0
        k = f"{s_key}|{d_key}"
        daily_totals[k] = daily_totals.get(k, 0.0) + (amt or 0.0)

    acc_map: dict[str, str] = {}
    for r in rows:
        s_key = str(r.get("nbmst") or r.get("nbten") or "").strip().upper()
        d_key = date_key(r.get("tdlap"))
        k = f"{s_key}|{d_key}"
        m = money_of(r)
        amt = vnd_of(r, m["tong"]) if m["tong"] is not None else 0.0
        group_sum = daily_totals.get(k, 0.0) if (s_key and d_key) else 0.0
        val = "331" if ((amt or 0.0) >= 5_000_000 or group_sum >= 5_000_000) else "1111"
        row_key = str(r.get("_key") or r.get("key") or normalize_invoice_key(r))
        acc_map[row_key] = val
    return acc_map


# ---------------------------------------------------------------------------
# Phân tích XML gốc an toàn (chống XXE) & JSON chi tiết (`/detail`)
# ---------------------------------------------------------------------------


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _find_child(elem: ET.Element | None, name: str) -> ET.Element | None:
    if elem is None:
        return None
    for child in elem:
        if _local_tag(child.tag) == name:
            return child
    return None


def _find_descendant(elem: ET.Element | None, name: str) -> ET.Element | None:
    if elem is None:
        return None
    for node in elem.iter():
        if _local_tag(node.tag) == name:
            return node
    return None


def _find_all_descendants(elem: ET.Element | None, name: str) -> list[ET.Element]:
    if elem is None:
        return []
    return [node for node in elem.iter() if _local_tag(node.tag) == name]


def _text_of(elem: ET.Element | None, name: str) -> str:
    node = _find_child(elem, name) if elem is not None else None
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def _extract_signer_from_cert(cert_b64: str) -> dict[str, str]:
    """Trích thông tin chứng thư (tên đơn vị, MST) an toàn từ khối X509Certificate DER."""
    cleaned = re.sub(r"\s+", "", cert_b64 or "")
    if not cleaned:
        return {"name": "", "mst": "", "subject": ""}
    try:
        raw = base64.b64decode(cleaned, validate=False)
    except Exception:
        return {"name": "", "mst": "", "subject": ""}
    text = raw.decode("utf-8", errors="ignore")
    mst_match = re.search(r"MST[:\s-]*(\d{10}(?:-\d{3})?)", text, re.IGNORECASE)
    mst = mst_match.group(1) if mst_match else ""
    # Tìm chuỗi tên doanh nghiệp đọc được trong chứng thư
    readable = re.findall(r"(?:CÔNG TY|CONG TY|HỘ KINH DOANH|HO KINH DOANH|DOANH NGHIỆP)[^\x00-\x1f]{4,120}", text, re.I)
    name = readable[0].strip() if readable else ""
    return {"name": name, "mst": mst, "subject": name or mst}


def _extract_ttkhac(parent: ET.Element | None) -> dict[str, str]:
    kv: dict[str, str] = {}
    ttkhac = _find_child(parent, "TTKhac") if parent is not None else None
    if ttkhac is None:
        return kv
    for tt in _find_all_descendants(ttkhac, "TTin"):
        k = _text_of(tt, "TTruong")
        v = _text_of(tt, "DLieu")
        if k and v:
            kv[k] = v
    return kv


def parse_invoice_xml(xml_bytes: bytes) -> dict[str, Any]:
    """Phân tích tệp `invoice.xml` gốc (chặn tuyệt đối XXE / DOCTYPE / ENTITY).

    Trả về cấu trúc `{source: 'xml', head, lines, fees, xml_totals}` tương thích 100% `report.js`
    kèm số liệu tổng tiền/MST trong XML để đối chiếu chéo với JSON cổng Thuế.
    """
    if not xml_bytes or not xml_bytes.strip():
        raise ValueError("Nội dung XML hóa đơn rỗng.")
    if _XXE_FORBIDDEN_RE.search(xml_bytes):
        raise ValueError("Phát hiện khai báo DOCTYPE/ENTITY không an toàn trong XML (chặn XXE).")

    # Bỏ UTF-8 BOM nếu có khi parse (file lưu đĩa vẫn giữ nguyên byte gốc!)
    clean_bytes = xml_bytes[3:] if xml_bytes.startswith(b"\xef\xbb\xbf") else xml_bytes
    root = ET.fromstring(clean_bytes)

    dl = _find_descendant(root, "DLHDon") or root
    ttchung = _find_child(dl, "TTChung")
    ndhdon = _find_child(dl, "NDHDon")
    nban = _find_child(ndhdon, "NBan")
    nmua = _find_child(ndhdon, "NMua")
    dshhdvu = _find_child(ndhdon, "DSHHDVu")
    ttoan = _find_child(ndhdon, "TToan")

    # Trích thông tin bổ sung (Mã tra cứu, link nhà cung cấp)
    ttkhac_all = {}
    ttkhac_all.update(_extract_ttkhac(ttchung))
    ttkhac_all.update(_extract_ttkhac(nban))
    ttkhac_all.update(_extract_ttkhac(ttoan))

    # Trích chữ ký số người bán & CQT
    dscks = _find_descendant(root, "DSCKS")
    seller_sig: dict[str, str] | None = None
    cqt_signed = False
    if dscks is not None:
        nb_sig_node = _find_child(dscks, "NBan")
        if nb_sig_node is not None and _find_descendant(nb_sig_node, "Signature") is not None:
            cert_node = _find_descendant(nb_sig_node, "X509Certificate")
            sign_time_node = _find_descendant(nb_sig_node, "SigningTime")
            cert_info = _extract_signer_from_cert(cert_node.text if cert_node is not None and cert_node.text else "")
            seller_sig = {
                "name": cert_info["name"] or _text_of(nban, "Ten"),
                "mst": cert_info["mst"],
                "subject": cert_info["subject"],
                "time": sign_time_node.text.strip() if sign_time_node is not None and sign_time_node.text else "",
            }
        cqt_node = _find_child(dscks, "CQT")
        if cqt_node is not None and _find_descendant(cqt_node, "Signature") is not None:
            cqt_signed = True

    # Hóa đơn liên quan (thay thế / điều chỉnh)
    ttlquan = _find_child(ttchung, "TTHDLQuan")
    related = None
    if ttlquan is not None:
        related = {
            "tchdon": _text_of(ttlquan, "TCHDon"),
            "lhdclquan": _text_of(ttlquan, "LHDCLQuan"),
            "khms": _text_of(ttlquan, "KHMSHDCLQuan"),
            "khhdon": _text_of(ttlquan, "KHHDCLQuan"),
            "shdon": _text_of(ttlquan, "SHDCLQuan"),
            "nlap": _text_of(ttlquan, "NLHDCLQuan"),
            "gchu": _text_of(ttlquan, "GChu"),
        }

    # Tổng tiền trong XML
    tgtcthue = _to_float_or_none(_text_of(ttoan, "TgTCThue"))
    tgtthue = _to_float_or_none(_text_of(ttoan, "TgTThue"))
    tgtttbso = _to_float_or_none(_text_of(ttoan, "TgTTTBSo"))
    ttcktmai = _to_float_or_none(_text_of(ttoan, "TTCKTMai")) or 0.0

    # Bảng phí / lệ phí ngoài dòng hàng
    fees: list[dict[str, Any]] = []
    dslphi = _find_child(ttoan, "DSLPhi")
    if dslphi is not None:
        for lphi in _find_all_descendants(dslphi, "LPhi"):
            ten_phi = _text_of(lphi, "TLPhi") or "Phí, lệ phí"
            tien_phi = _to_float_or_none(_text_of(lphi, "TPhi"))
            if tien_phi:
                fees.append({"ten": ten_phi, "tien": tien_phi})

    # Dòng hàng hóa (Chiết khấu thương mại TChat == 3 đảo dấu âm như report.js / hddt-api.js)
    lines: list[dict[str, Any]] = []
    if dshhdvu is not None:
        for hh in _find_all_descendants(dshhdvu, "HHDVu"):
            tchat_num = int(_to_float_or_none(_text_of(hh, "TChat")) or 1)
            tchat_str = TCHAT_LABEL.get(tchat_num, "Hàng hóa, dịch vụ")
            sl = _to_float_or_none(_text_of(hh, "SLuong"))
            dgia = _to_float_or_none(_text_of(hh, "DGia"))
            ck = _to_float_or_none(_text_of(hh, "STCKhau"))
            thtien = _to_float_or_none(_text_of(hh, "ThTien"))
            tsuat = _text_of(hh, "TSuat")
            hh_kv = _extract_ttkhac(hh)
            tthue = _to_float_or_none(_text_of(hh, "TThue") or hh_kv.get("VATAmount") or hh_kv.get("TThue"))
            if tchat_num == 3:
                if dgia is not None:
                    dgia = -abs(dgia)
                if thtien is not None:
                    thtien = -abs(thtien)
                if tthue is not None:
                    tthue = -abs(tthue)
            lines.append(
                {
                    "ma": _text_of(hh, "MHHDVu"),
                    "tchat": tchat_str,
                    "tchatNum": tchat_num,
                    "ten": _text_of(hh, "THHDVu"),
                    "dvt": _text_of(hh, "DVTinh"),
                    "sl": sl,
                    "dgia": dgia,
                    "ck": ck,
                    "thtien": thtien,
                    "tsuat": tsuat,
                    "tthue": tthue,
                }
            )

    # Trích mã tra cứu + link nhà cung cấp từ TTKhac
    lookup_code = ""
    lookup_link = ""
    for k, v in ttkhac_all.items():
        kl = k.lower()
        if not lookup_code and any(tok in kl for tok in ("matracuu", "transactionid", "fkey", "lookupcode", "mã tra cứu", "code")):
            lookup_code = v
        if not lookup_link and (v.startswith("http://") or v.startswith("https://")):
            lookup_link = v

    head = {
        "khmshdon": _text_of(ttchung, "KHMSHDon"),
        "khhdon": _text_of(ttchung, "KHHDon"),
        "shdon": _text_of(ttchung, "SHDon"),
        "nlap": _text_of(ttchung, "NLap"),
        "dvtte": _text_of(ttchung, "DVTTe") or "VND",
        "tgia": _to_float_or_none(_text_of(ttchung, "TGia")) or 1.0,
        "httt": _text_of(ttchung, "HTTToan"),
        "nbmst": _text_of(nban, "MST"),
        "nbten": _text_of(nban, "Ten"),
        "nbdchi": _text_of(nban, "DChi"),
        "nmmst": _text_of(nmua, "MST"),
        "nmten": _text_of(nmua, "Ten"),
        "nmdchi": _text_of(nmua, "DChi"),
        "nmhvten": _text_of(nmua, "HVTNMHang"),
        "tgtcthue": tgtcthue,
        "tgtthue": tgtthue,
        "tgtttbso": tgtttbso,
        "tgtttbchu": _text_of(ttoan, "TgTTTBChu"),
        "ttcktmai": ttcktmai,
        "seller": seller_sig,
        "cqtSigned": cqt_signed,
        "related": related,
        "lookupCode": lookup_code,
        "lookupLink": lookup_link,
        "ttkhac": ttkhac_all,
    }

    return {
        "source": "xml",
        "head": head,
        "lines": lines,
        "fees": fees,
    }


def parse_detail_json(detail: dict[str, Any]) -> dict[str, Any]:
    """Chuyển đổi phản hồi JSON `/detail` (cho HĐ không mã `ttxly === 6` hoặc fallback) về cùng chuẩn với XML."""
    lines: list[dict[str, Any]] = []
    for hh in detail.get("hdhhdvu") or []:
        if not isinstance(hh, dict):
            continue
        tchat_num = int(hh.get("tchat") or 1)
        tchat_str = TCHAT_LABEL.get(tchat_num, "Hàng hóa, dịch vụ")
        sl = _to_float_or_none(hh.get("sluong"))
        dgia = _to_float_or_none(hh.get("dgia"))
        ck = _to_float_or_none(hh.get("stckhau"))
        thtien = _to_float_or_none(hh.get("thtien"))
        tsuat = str(hh.get("ltsuat") or (f"{hh['tsuat']}%" if hh.get("tsuat") not in (None, "") else ""))
        tthue = _to_float_or_none(hh.get("tthue"))
        if tchat_num == 3:
            if dgia is not None:
                dgia = -abs(dgia)
            if thtien is not None:
                thtien = -abs(thtien)
            if tthue is not None:
                tthue = -abs(tthue)
        lines.append(
            {
                "ma": str(hh.get("mhhdvu") or ""),
                "tchat": tchat_str,
                "tchatNum": tchat_num,
                "ten": str(hh.get("ten") or ""),
                "dvt": str(hh.get("dvtinh") or ""),
                "sl": sl,
                "dgia": dgia,
                "ck": ck,
                "thtien": thtien,
                "tsuat": tsuat,
                "tthue": tthue,
            }
        )

    head = {
        "khmshdon": str(detail.get("khmshdon") or ""),
        "khhdon": str(detail.get("khhdon") or ""),
        "shdon": str(detail.get("shdon") or ""),
        "nlap": str(detail.get("tdlap") or ""),
        "dvtte": str(detail.get("dvtte") or "VND"),
        "tgia": _to_float_or_none(detail.get("tgia")) or 1.0,
        "httt": str(detail.get("thtttoan") or detail.get("httt") or ""),
        "nbmst": str(detail.get("nbmst") or ""),
        "nbten": str(detail.get("nbten") or ""),
        "nbdchi": str(detail.get("nbdchi") or ""),
        "nmmst": str(detail.get("nmmst") or ""),
        "nmten": str(detail.get("nmten") or ""),
        "nmdchi": str(detail.get("nmdchi") or ""),
        "nmhvten": str(detail.get("nmtnmua") or ""),
        "tgtcthue": _to_float_or_none(detail.get("tgtcthue")),
        "tgtthue": _to_float_or_none(detail.get("tgtthue")),
        "tgtttbso": _to_float_or_none(detail.get("tgtttbso")),
        "tgtttbchu": str(detail.get("tgtttbchu") or ""),
        "ttcktmai": _to_float_or_none(detail.get("ttcktmai")) or 0.0,
        "seller": None,
        "cqtSigned": False,
        "related": None,
        "lookupCode": "",
        "lookupLink": "",
        "ttkhac": {},
    }
    return {
        "source": "detail",
        "head": head,
        "lines": lines,
        "fees": [],
    }


def original_lookup(row: dict[str, Any], head: dict[str, Any] | None) -> dict[str, str]:
    """Nhận diện nhà cung cấp HĐĐT + mã tra cứu + link tra cứu gốc."""
    h = head or {}
    code = str(h.get("lookupCode") or "")
    link = str(h.get("lookupLink") or "")
    haystack = " ".join(
        [
            str(row.get("ncc") or ""),
            str(row.get("tvan") or ""),
            link,
            " ".join(f"{k} {v}" for k, v in (h.get("ttkhac") or {}).items()),
        ]
    )
    name = ""
    for prov_name, _slug, regex, default_link in PROVIDERS:
        if regex.search(haystack):
            name = prov_name
            if not link:
                link = default_link
            break
    return {"name": name, "code": code, "link": link}


# ---------------------------------------------------------------------------
# Dòng hàng hóa chuẩn hóa + Suy luận thuế suất & bù làm tròn 1-2đ + Trừ chiết khấu
# ---------------------------------------------------------------------------


def _sum_round2(items: list[Any], fn) -> float:
    return round2(sum((fn(x) or 0.0) for x in items))


def invoice_lines(r: dict[str, Any], d: dict[str, Any]) -> list[dict[str, Any]]:
    """Chuẩn hóa dòng hàng hóa + suy thuế suất + tính thuế thiếu + bù 1–2đ + gắn dòng phí (khớp 100% report.js)."""
    lines = [{**l, "tsuat": pct_name(l.get("tsuat"))} for l in (d.get("lines") or [])]
    rates = rates_of(r)

    blank = [l for l in lines if not l.get("tsuat") and l.get("thtien") and l.get("tchat") != "Ghi chú, diễn giải"]
    if blank and rates:
        left = [
            x
            for x in rates
            if abs((x.get("thtien") or 0.0) - _sum_round2([l for l in lines if l.get("tsuat") == x.get("tsuat")], lambda l: l.get("thtien"))) >= 1
        ]
        pick = rates[0] if len(rates) == 1 else (left[0] if len(left) == 1 else None)
        if pick:
            for l in blank:
                l["tsuat"] = pick["tsuat"]
                l["tsuatSuy"] = True

    for l in lines:
        p = pct_of(l.get("tsuat"))
        if (l.get("tthue") is None or (l.get("tsuatSuy") and l.get("tthue") == 0 and p)) and p is not None and l.get("thtien") is not None:
            l["tthue"] = round_vnd((float(l["thtien"]) * p) / 100.0)
            l["tthueTinh"] = True

    for x in rates:
        if x.get("tthue") is None:
            continue
        same = [l for l in lines if l.get("tsuat") == x.get("tsuat")]
        tinh = [l for l in same if l.get("tthueTinh")]
        diff = round2(float(x["tthue"]) - _sum_round2(same, lambda l: l.get("tthue")))
        if diff and tinh and abs(diff) <= len(tinh):
            tinh[-1]["tthue"] = (tinh[-1].get("tthue") or 0) + diff

    fees = [
        {"ten": FEE_NAMES.get(str(p.get("ten") or ""), str(p.get("ten") or "Phí, lệ phí")), "tien": p.get("tien")}
        for p in (d.get("fees") or [])
    ]
    thieu = round2((_to_float_or_none(r.get("tgtphi")) or 0.0) - _sum_round2(fees, lambda p: p.get("tien")))
    if thieu > 0:
        fees.append({"ten": "Phí, lệ phí", "tien": thieu})

    fee_rows = [
        {
            "tchat": "Phí, lệ phí",
            "ten": p["ten"],
            "dvt": "",
            "sl": None,
            "dgia": None,
            "ck": None,
            "thtien": p["tien"],
            "tsuat": "",
            "tthue": None,
        }
        for p in fees
    ]
    return [*lines, *fee_rows]


def net_discount(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Phân bổ dòng chiết khấu âm vào các dòng dương theo tỷ lệ giá trị (cho Phụ lục giảm thuế GTGT & BK-HĐKD)."""
    pos = [l for l in items if (l.get("thtien") or 0) > 0]
    neg = [l for l in items if (l.get("thtien") or 0) < 0]
    p_sum = _sum_round2(pos, lambda l: l.get("thtien"))
    n_sum = _sum_round2(neg, lambda l: l.get("thtien"))
    if not neg or not pos or p_sum + n_sum <= 0:
        return items

    out = [dict(l) for l in pos]
    weights = [(float(l.get("thtien") or 0.0) / p_sum) for l in pos]
    big = max(out, key=lambda l: float(l.get("thtien") or 0.0))

    for key in ("thtien", "tthue"):
        tru = _sum_round2(neg, lambda l: l.get(key))
        used = 0.0
        for item, w in zip(out, weights):
            if item is not big:
                delta = round_vnd(tru * w)
                item[key] = (item.get(key) or 0.0) + delta
                used += delta
        big[key] = round2((big.get(key) or 0.0) + tru - used)
    return out


# ---------------------------------------------------------------------------
# Động cơ Kiểm tra Rủi ro 3 Màu + Soi Lệch Chéo JSON vs XML + Rủi ro MST BHP
# ---------------------------------------------------------------------------


def cash_limit(r: dict[str, Any]) -> float:
    """Luật thuế GTGT 2024: từ 01/07/2025 (>= 2025-06-30T17:00:00Z) mốc tiền mặt là 5 triệu; trước đó 20 triệu."""
    return 5_000_000.0 if str(r.get("tdlap") or "") >= "2025-06-30T17:00:00" else 20_000_000.0


def _is_goods_line(l: dict[str, Any]) -> bool:
    return l.get("tchat") not in ("Phí, lệ phí", "Ghi chú, diễn giải")


def evaluate_mst_risk(r: dict[str, Any], illegal_hits: dict[str, Any] | None) -> tuple[str, str]:
    """Đánh giá rủi ro MST đối tác dựa trên kết quả BHP công khai (khớp `mstRisk` trong `report.js`)."""
    kind = r.get("kind") or "purchase"
    mst = str(r.get("nbmst") if kind == "purchase" else r.get("nmmst") or "").strip()
    if not mst:
        return ("", "")
    if illegal_hits is None:
        return ("Không tra được", "")
    hit_entry = illegal_hits.get(mst)
    if not hit_entry:
        return ("Không có tên", "")

    # Hỗ trợ cả dạng mới từ client.check_illegal_bhp lẫn dạng legacy `recs/invs` của report.js
    if "recs" in hit_entry:
        recs = hit_entry.get("recs") or []
        loai_want = 1 if kind == "purchase" else 2
        rec = next((x for x in recs if x.get("loai") == loai_want), recs[0] if recs else None)
        if not rec:
            return ("Không có tên", "")
        invs = hit_entry.get("invs") or []
        inv_hit = any(ref_key({**x, "nbmst": ""}) == ref_key({**r, "nbmst": ""}) for x in invs)
        why_parts = [
            f"lý do: {rec['ldo']}" if rec.get("ldo") else "",
            f"công khai {date_vn(rec['nckhai'])}" if rec.get("nckhai") else "",
            f"CQT {rec['cqt']}" if rec.get("cqt") else "",
        ]
        why = ", ".join(p for p in why_parts if p)
        role_text = "Người bán" if kind == "purchase" else "Người mua"
        list_role = "người bán" if rec.get("loai") == 1 else "người mua"
        return (
            "Có tên – HĐ bị nêu tên" if inv_hit else "Có tên",
            f"{role_text} {mst} có tên trong danh sách công khai {list_role} sử dụng hóa đơn không hợp pháp"
            + (f" ({why})" if why else "")
            + ("; hóa đơn này bị nêu tên" if inv_hit else ""),
        )

    invs = hit_entry.get("invoices") or []
    inv_hit = any(ref_key({**x, "nbmst": ""}) == ref_key({**r, "nbmst": ""}) for x in invs)
    role_text = "Người bán" if kind == "purchase" else "Người mua"
    ncnhat = date_vn(hit_entry.get("ncnhat"))
    detail = f"{role_text} {mst} có tên trong danh sách công khai sử dụng hóa đơn không hợp pháp (BHP)"
    if ncnhat:
        detail += f" (cập nhật {ncnhat})"
    if inv_hit:
        detail += "; hóa đơn này bị nêu tên"
    return ("Có tên – HĐ bị nêu tên" if inv_hit else "Có tên", detail)


def evaluate_invoice_risk(
    r: dict[str, Any],
    detail: dict[str, Any] | None = None,
    *,
    company_mst: str = "",
    company_name: str = "",
    illegal_hits: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Đánh giá rủi ro 3 màu (Xanh / Vàng / Đỏ) + soi lệch chéo JSON cổng Thuế với XML gốc."""
    notes: list[str] = []
    level = OK

    def add(lv: int, text: str) -> None:
        nonlocal level
        notes.append(text)
        if lv > level:
            level = lv

    tthai = int(r.get("tthai") or 0)
    m = money_of(r)
    tol = 0.05 if is_foreign(r) else 1.0

    # 1. Trạng thái hóa đơn
    if tthai == 6:
        add(BAD, "Hóa đơn đã bị hủy – không dùng để kê khai")
    elif tthai == 4:
        add(BAD, "Hóa đơn đã bị thay thế – kê khai theo hóa đơn thay thế")
    elif tthai == 5:
        add(WARN, "Hóa đơn đã bị điều chỉnh – xem hóa đơn điều chỉnh")
    elif tthai == 2:
        add(WARN, f"Hóa đơn thay thế cho {r.get('goc') or 'hóa đơn khác'}")
    elif tthai == 3:
        add(WARN, f"Hóa đơn điều chỉnh cho {r.get('goc') or 'hóa đơn khác'}")

    h = (detail or {}).get("head") or {}

    # 2. Đối chiếu số học trên hóa đơn
    math_status = ""
    if not m["khongThue"] and m["cthue"] is not None and m["thue"] is not None and m["tong"] is not None:
        diff = round2(m["tong"] - (m["cthue"] + m["thue"] + (m["phi"] or 0.0)))
        ttcktmai = float(h.get("ttcktmai") or 0.0)
        if abs(diff) > tol and abs(diff + ttcktmai) > tol:
            add(BAD, f"Tổng thanh toán lệch {fmt_vnd(diff)} so với tiền chưa thuế + thuế + phí")
            math_status = f"Lệch {fmt_vnd(diff)}"

    if detail and detail.get("lines") and m["cthue"] is not None:
        goods = [l for l in invoice_lines(r, detail) if _is_goods_line(l)]
        sums = [
            _sum_round2(goods, lambda l: l.get("thtien")),
            _sum_round2([l for l in goods if l.get("tchat") != "Khuyến mại"], lambda l: l.get("thtien")),
        ]
        ck = float(h.get("ttcktmai") or 0.0)
        if goods and not any(
            abs(x - m["cthue"]) <= tol or (ck and abs(x - ck - m["cthue"]) <= tol) for x in sums
        ):
            diff = round2(sums[0] - m["cthue"])
            add(WARN, f"Cộng các dòng hàng lệch {fmt_vnd(diff)} so với tiền chưa thuế của hóa đơn")
            if not math_status:
                math_status = f"Dòng hàng lệch {fmt_vnd(diff)}"

    if not is_foreign(r):
        for x in rates_of(r):
            p = pct_of(x.get("tsuat"))
            if not p or x.get("thtien") is None or x.get("tthue") is None:
                continue
            n_lines = (
                sum(1 for l in (detail.get("lines") or []) if pct_of(l.get("tsuat")) == p)
                if detail and detail.get("lines")
                else 0
            )
            diff = round2(float(x["tthue"]) - (float(x["thtien"]) * p) / 100.0)
            limit = max(1.0, n_lines * 0.5 + 1.0 if n_lines else 50.0)
            if abs(diff) > limit:
                add(WARN, f"Tiền thuế {p:g}% lệch {fmt_vnd(diff)} so với thành tiền × thuế suất")
                if not math_status:
                    math_status = f"Thuế {p:g}% lệch {fmt_vnd(diff)}"

    if not math_status and m["tong"] is not None:
        math_status = "Khớp (cả dòng hàng)" if (detail and detail.get("lines")) else "Khớp"

    # 3. ĐỘC QUYỀN TAXCAP DESKTOP: Soi lệch chéo dữ liệu JSON cổng Thuế vs XML gốc!
    xml_mismatch = False
    if detail and detail.get("source") == "xml" and h:
        xml_tong = _to_float_or_none(h.get("tgtttbso"))
        xml_cthue = _to_float_or_none(h.get("tgtcthue"))
        xml_thue = _to_float_or_none(h.get("tgtthue"))

        if m["tong"] is not None and xml_tong is not None and abs(m["tong"] - xml_tong) > tol:
            xml_mismatch = True
            add(BAD, f"Lệch dữ liệu JSON vs XML gốc: Tổng tiền JSON {fmt_vnd(m['tong'])} ≠ XML {fmt_vnd(xml_tong)}")
        if not m["khongThue"] and m["cthue"] is not None and xml_cthue is not None and abs(m["cthue"] - xml_cthue) > tol:
            xml_mismatch = True
            add(BAD, f"Lệch dữ liệu JSON vs XML gốc: Tiền chưa thuế JSON {fmt_vnd(m['cthue'])} ≠ XML {fmt_vnd(xml_cthue)}")
        if not m["khongThue"] and m["thue"] is not None and xml_thue is not None and abs(m["thue"] - xml_thue) > tol:
            xml_mismatch = True
            add(BAD, f"Lệch dữ liệu JSON vs XML gốc: Tiền thuế JSON {fmt_vnd(m['thue'])} ≠ XML {fmt_vnd(xml_thue)}")
        if r.get("nbmst") and h.get("nbmst") and base10(r.get("nbmst")) != base10(h.get("nbmst")):
            xml_mismatch = True
            add(BAD, f"Lệch MST người bán giữa JSON ({r.get('nbmst')}) và XML gốc ({h.get('nbmst')})")
        if r.get("nmmst") and h.get("nmmst") and base10(r.get("nmmst")) != base10(h.get("nmmst")):
            xml_mismatch = True
            add(BAD, f"Lệch MST người mua giữa JSON ({r.get('nmmst')}) và XML gốc ({h.get('nmmst')})")

    # 4. Thanh toán tiền mặt (mua vào)
    kind = r.get("kind") or "purchase"
    if kind == "purchase" and counted(r) and m["tong"] is not None:
        tong_vnd = vnd_of(r, m["tong"]) or 0.0
        lim_val = cash_limit(r)
        if tong_vnd >= lim_val:
            pay_raw = str(h.get("httt") or r.get("httt") or r.get("thtttoan") or "")
            pay = plain_text(pay_raw)
            has_cash = bool(re.search(r"\b(TM|TIEN MAT)\b", pay))
            has_bank = bool(re.search(r"\b(CK|CHUYEN KHOAN|NGAN HANG|THE)\b", pay))
            lim_str = "5" if lim_val == 5_000_000.0 else "20"
            if has_cash and not has_bank:
                add(BAD, f"Từ {lim_str} triệu đồng nhưng ghi thanh toán tiền mặt – không đủ điều kiện khấu trừ thuế GTGT")
            elif has_cash:
                add(WARN, f"Từ {lim_str} triệu đồng, hình thức {pay_raw} – cần chứng từ thanh toán không dùng tiền mặt")

    # 5. Chữ ký số trong XML gốc
    sig_status = ""
    signer_name = ""
    if detail:
        if detail.get("source") != "xml":
            sig_status = "Không có XML gốc"
        elif not h.get("seller"):
            sig_status = "Không có"
            add(BAD, "XML không có chữ ký số của người bán")
        else:
            seller = h["seller"]
            sig_status = f"Có chữ ký người bán{' + CQT' if h.get('cqtSigned') else ''}"
            signer_name = str(seller.get("name") or seller.get("subject") or "")
            if seller.get("mst") and r.get("nbmst") and base10(seller["mst"]) != base10(r.get("nbmst")):
                add(WARN, f"Chứng thư số của MST {seller['mst']}, khác MST người bán {r.get('nbmst')}")
            if seller.get("time") and r.get("tdlap"):
                m_sig = month_of(seller["time"])
                m_inv = month_of(r.get("tdlap"))
                if m_sig is not None and m_inv is not None and m_sig != m_inv:
                    add(WARN, f"Ký số ngày {date_vn(seller['time'])}, khác tháng lập hóa đơn – lưu ý kỳ kê khai")

    # 6. Đối chiếu người mua của hóa đơn mua vào = doanh nghiệp đang đồng bộ
    if kind == "purchase":
        if company_mst and r.get("nmmst") and base10(r.get("nmmst")) != base10(company_mst):
            add(WARN, f"MST người mua {r.get('nmmst')} khác MST đang đăng nhập {company_mst}")
        elif company_name and r.get("nmten") and plain_text(r.get("nmten")) != plain_text(company_name):
            add(WARN, f'Tên người mua "{r.get("nmten")}" khác tên đăng ký thuế')

    # 7. Rủi ro MST đối tác trong danh sách BHP công khai
    bhp_label, bhp_detail = evaluate_mst_risk(r, illegal_hits)
    if bhp_label.startswith("Có tên"):
        add(BAD, bhp_detail)

    return {
        "level": level,
        "riskLevel": RISK_LEVEL_KEY[level],
        "levelLabel": RISK_LEVEL_TEXT[level],
        "notes": notes,
        "math": math_status,
        "sig": sig_status,
        "signer": signer_name,
        "xmlMismatch": xml_mismatch,
        "bhpLabel": bhp_label,
        "bhpDetail": bhp_detail,
    }


# ---------------------------------------------------------------------------
# Lập kế hoạch Đồng bộ Thông minh 2 Bước (dựa trên SQLite `invoices_cache`)
# ---------------------------------------------------------------------------


def plan_two_step_sync(
    portal_rows: list[dict[str, Any]],
    cached_map: dict[str, dict[str, Any]],
    *,
    need_xml: bool = True,
    need_html: bool = False,
    need_pdf: bool = False,
) -> dict[str, Any]:
    """So sánh danh sách hóa đơn mới kéo từ cổng Thuế với SQLite `invoices_cache`:

    - Hóa đơn mới chưa có trong SQLite -> đưa vào `to_download` (`reason="new"`).
    - Hóa đơn đã có nhưng đổi `tthai` hoặc `ttxly` (vd Mới -> Bị hủy / Bị thay thế / Bị điều chỉnh)
      -> đưa vào `to_download` (`reason="status_changed"`) và ghi vào `status_changed_alerts`!
    - Hóa đơn không đổi trạng thái và các tệp đĩa yêu cầu vẫn nguyên vẹn -> đưa vào `reused` (bỏ qua gọi API tải lại!).
    """
    to_download: list[dict[str, Any]] = []
    reused: list[dict[str, Any]] = []
    status_changed_alerts: list[dict[str, Any]] = []

    for row in portal_rows:
        inv_id = str(row.get("id") or row.get("_key") or normalize_invoice_key(row))
        prev = cached_map.get(inv_id)
        next_tthai = int(row.get("tthai") or 0)
        next_ttxly = int(row.get("ttxly") or 0)

        if prev is None:
            to_download.append({"row": row, "reason": "new", "cached": None})
            continue

        if prev["tthai"] != next_tthai or prev["ttxly"] != next_ttxly:
            status_changed_alerts.append(
                {
                    "invoiceId": inv_id,
                    "khhdon": str(row.get("khhdon") or ""),
                    "shdon": str(row.get("shdon") or ""),
                    "prevTthai": prev["tthai"],
                    "nextTthai": next_tthai,
                    "prevTtxly": prev["ttxly"],
                    "nextTtxly": next_ttxly,
                }
            )
            to_download.append({"row": row, "reason": "status_changed", "cached": prev})
            continue

        # Kiểm tra các tệp cần thiết có còn tồn tại trên ổ cứng không
        missing_file = False
        if need_xml and next_ttxly != 6:
            xml_p = prev.get("xml_path") or ""
            if not xml_p or not Path(xml_p).is_file():
                missing_file = True
        if need_html and next_ttxly != 6:
            html_p = prev.get("html_path") or ""
            if not html_p or not Path(html_p).is_file():
                missing_file = True
        if need_pdf:
            pdf_p = prev.get("pdf_path") or ""
            if not pdf_p or not Path(pdf_p).is_file():
                missing_file = True

        if missing_file:
            to_download.append({"row": row, "reason": "missing_artifact", "cached": prev})
        else:
            reused.append({"row": row, "cached": prev})

    return {
        "toDownload": to_download,
        "reused": reused,
        "statusChangedAlerts": status_changed_alerts,
        "stats": {
            "total": len(portal_rows),
            "downloadCount": len(to_download),
            "reusedCount": len(reused),
            "statusChangedCount": len(status_changed_alerts),
        },
    }
