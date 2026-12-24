"""Bộ phân tích HTML và quy tắc nghiệp vụ cho phân hệ Hồ sơ thuế (DVC & Thuế điện tử).

Kế thừa chính xác 1-1 từ `content/hoso/gdt-api.js`, `content/hoso/hoso-content.js`
và `panels/hoso/panel-hoso.js`, sử dụng `html.parser` chuẩn Python (thuần stdlib,
không phụ thuộc thư viện ngoài và an toàn tuyệt đối trước các tệp HTML bất thường).
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from typing import Any

from core.license.manager import normalize_mst

DOWNLOAD_ROOT = "HoSoThue"
SPLIT_DATE_ISO = "2025-07-01"
TDT_MIN_DATE_ISO = "2000-01-01"
TDT_MAX_DATE_ISO = "2025-06-30"
MAX_MONTHS = 12
PAGE_SIZE = 100

# Cấu hình hai nguồn tra cứu trên trang /tthc/tchs — giữ nguyên tên cột và hành vi như gdt-api.js
SOURCES: dict[str, dict[str, Any]] = {
    "tdt": {
        "folder": "ThueDienTu",
        "form_id": "form_search_tdt",
        "method": "POST",
        "url": "",
        "fields": {
            "tuNgay": "tuNgay_tdt",
            "denNgay": "denNgay_tdt",
            "maToKhai": "maToKhai_tdt",
        },
        "cols": {
            "maGiaoDich": 1,
            "toKhai": 2,
            "kyTinhThue": 3,
            "loaiToKhai": 4,
            "lanNop": 5,
            "lanBoSung": 6,
            "ngayNop": 7,
            "noiNop": 8,
            "trangThai": 9,
        },
        "default_loai": "ETAX",
        "keep_captcha_on_paging": True,
    },
    "dvc": {
        "folder": "DVC",
        "form_id": "form-search-advanced",
        "method": "GET",
        "url": "/tthc/ho-so/search",
        "fields": {
            "tuNgay": "tuNgay",
            "denNgay": "denNgay",
            "maToKhai": "maToKhai",
        },
        "cols": {
            "maHoSo": 2,
            "tenTTHC": 3,
            "toKhai": 4,
            "kyTinhThue": 5,
            "loaiToKhai": 6,
            "lanBoSung": 7,
            "lanNop": 8,
            "noiNop": 9,
            "ngayNop": 10,
            "trangThai": 11,
        },
        "default_loai": "",
        "keep_captcha_on_paging": False,
    },
}

KIND_LABEL = {"hoso": "HoSo", "thongbao": "ThongBao"}
KIND_NONE = {"hoso": "Không có tờ khai", "thongbao": "Không có thông báo"}

_INVALID_FS_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SAFE_EXT_RE = re.compile(r"(\.[A-Za-z0-9]{1,5})$")
_REJECTED_RE = re.compile(r"không chấp nhận|từ chối", re.IGNORECASE)
_PAGE_INFO_RE = re.compile(
    r"Trang\s*(\d*)\s*/\s*(\d+)\s*[—–-]?\s*Tổng số bản ghi:\s*(\d+)",
    re.IGNORECASE,
)
_CAPTCHA_ERR_RE = re.compile(r"captcha|mã xác nhận", re.IGNORECASE)
_MST_TOKEN_RE = re.compile(r"\b(\d{10}(?:-\d{3})?(?:-ql)?)\b", re.IGNORECASE)
_MST_LABEL_RE = re.compile(
    r"(?:Mã số thuế|MST)\s*[:\-]?\s*(\d{10}(?:-\d{3})?(?:-ql)?)",
    re.IGNORECASE,
)
_MST_SCRIPT_RE = re.compile(
    r"""["']?(?:mst|maSoThue|tin|taxCode)["']?\s*[:=]\s*["'](\d{10}(?:-\d{3})?(?:-ql)?)["']""",
    re.IGNORECASE,
)


def folder_of(source: str) -> str:
    spec = SOURCES.get(str(source or "").strip().lower())
    return str(spec["folder"]) if spec else "HoSo"


def safe_hoso_name(raw: str, fallback: str = "CongTy", max_len: int = 120) -> str:
    """Làm sạch tên file/thư mục hợp lệ trên Windows/macOS/Linux (giữ tiếng Việt có dấu)."""
    cleaned = _INVALID_FS_CHARS.sub("_", str(raw or ""))
    cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = cleaned[:max_len].strip(" .")
    return cleaned or fallback


def build_hoso_filename(
    ma_giao_dich: str,
    kind: str,
    original_file_name: str = "",
    *,
    index: int = 0,
    total_files: int = 1,
) -> str:
    """Quy tắc đặt tên file chuẩn của TaxCap: `<maGiaoDich>_<HoSo|ThongBao>[_n].<ext>`."""
    safe_code = safe_hoso_name(ma_giao_dich, fallback="HoSo", max_len=64)
    label = KIND_LABEL.get(kind, "HoSo")
    cleaned_orig = safe_hoso_name(original_file_name, fallback="", max_len=120)
    ext_match = _SAFE_EXT_RE.search(cleaned_orig)
    ext = ext_match.group(1) if ext_match else ""
    suffix = f"_{index + 1}" if total_files > 1 else ""
    return f"{safe_code}_{label}{suffix}{ext}"


def is_rejected_status(trang_thai: str) -> bool:
    return bool(_REJECTED_RE.search(str(trang_thai or "")))


def iso_to_vn_date(iso_str: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(iso_str or "").strip())
    if not m:
        return str(iso_str or "").strip()
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"


def vn_to_iso_date(vn_str: str) -> str:
    raw = str(vn_str or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        return raw
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", raw)
    if not m:
        return raw
    return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"


def _add_months(d: date, months: int) -> date:
    total_m = d.month - 1 + months
    year = d.year + total_m // 12
    month = total_m % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def validate_hoso_date_range(
    source: str,
    from_date_str: str,
    to_date_str: str,
    *,
    today: date | None = None,
) -> tuple[bool, str]:
    """Kiểm tra hợp lệ khoảng ngày theo nguồn mốc 01/07/2025 và giới hạn tối đa 12 tháng."""
    src = str(source or "dvc").strip().lower()
    if src not in SOURCES:
        return False, f"Nguồn tra cứu không hợp lệ: {source}"

    from_iso = vn_to_iso_date(from_date_str)
    to_iso = vn_to_iso_date(to_date_str)
    try:
        d_from = date.fromisoformat(from_iso)
        d_to = date.fromisoformat(to_iso)
    except ValueError:
        return False, "Hãy chọn đầy đủ Từ ngày và Đến ngày hợp lệ."

    if d_from > d_to:
        return False, "Từ ngày không được sau Đến ngày."

    today_ref = today or date.today()
    if src == "tdt":
        if from_iso < TDT_MIN_DATE_ISO:
            return False, f"Thuế điện tử: chỉ tra cứu từ {iso_to_vn_date(TDT_MIN_DATE_ISO)}."
        if to_iso > TDT_MAX_DATE_ISO:
            return False, f"Thuế điện tử: chỉ áp dụng cho hồ sơ nộp trước 01/07/2025 (tối đa {iso_to_vn_date(TDT_MAX_DATE_ISO)})."
    else:
        max_iso = today_ref.isoformat()
        if from_iso < SPLIT_DATE_ISO:
            return False, "Dịch vụ công: chỉ tra cứu hồ sơ nộp từ 01/07/2025 trở đi."
        if to_iso > max_iso:
            return False, f"Dịch vụ công: chỉ tra cứu đến ngày {iso_to_vn_date(max_iso)}."

    # Khớp quy tắc gdt-api.js: to >= add_months(from, 12) => vượt quá 12 tháng
    limit_exclusive = _add_months(d_from, MAX_MONTHS)
    if d_to >= limit_exclusive:
        return False, f"Khoảng ngày tra cứu tối đa {MAX_MONTHS} tháng mỗi lần."

    return True, ""


# ---------------------------------------------------------------------------
# Cây DOM nhẹ nội bộ (thuần stdlib HTMLParser) phục vụ trích xuất 1-1 với gdt-api.js
# ---------------------------------------------------------------------------

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[Any] = field(default_factory=list)  # _Node | str
    parent: _Node | None = field(default=None, repr=False)

    def attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name.lower(), default)

    def classes(self) -> set[str]:
        return set(self.attr("class").split())

    def text(self) -> str:
        parts: list[str] = []

        def _walk(node: Any) -> None:
            if isinstance(node, str):
                parts.append(node)
            elif isinstance(node, _Node):
                if node.tag in ("script", "style"):
                    return
                for ch in node.children:
                    _walk(ch)

        _walk(self)
        return re.sub(r"\s+", " ", "".join(parts)).strip()

    def iter_elements(self) -> list[_Node]:
        out: list[_Node] = []
        stack: list[_Node] = [self]
        while stack:
            curr = stack.pop()
            out.append(curr)
            for ch in reversed(curr.children):
                if isinstance(ch, _Node):
                    stack.append(ch)
        return out


class _MiniDomBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self._stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = _Node(tag=t, attrs=attr_map, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        if t not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = _Node(tag=t, attrs=attr_map, parent=self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == t:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def _parse_dom(html: str) -> _Node:
    parser = _MiniDomBuilder()
    parser.feed(str(html or ""))
    parser.close()
    return parser.root


def _extract_mst_from_dom(root: _Node, raw_html: str) -> str | None:
    elements = root.iter_elements()

    # 1. Thuộc tính data-mst, input name/id chứa mst, hoặc .user-header
    for el in elements:
        if el.attr("data-mst"):
            m = _MST_TOKEN_RE.search(el.attr("data-mst"))
            if m:
                norm = normalize_mst(m.group(1))
                if norm:
                    return norm
        if el.tag == "input":
            nm = el.attr("name").lower()
            el_id = el.attr("id").lower()
            if "mst" in nm or "masothue" in nm or "mst" in el_id:
                m = _MST_TOKEN_RE.search(el.attr("value"))
                if m:
                    norm = normalize_mst(m.group(1))
                    if norm:
                        return norm
        cls = el.classes()
        if "user-header" in cls or "user-name" in cls or "mst" in cls:
            m = _MST_TOKEN_RE.search(el.text())
            if m:
                norm = normalize_mst(m.group(1))
                if norm:
                    return norm

    # 2. Nhãn "Mã số thuế" / "MST" trong nội dung trang
    full_text = root.text()
    m_lbl = _MST_LABEL_RE.search(full_text)
    if m_lbl:
        norm = normalize_mst(m_lbl.group(1))
        if norm:
            return norm

    # 3. Quét biến cấu hình trong script
    m_scr = _MST_SCRIPT_RE.search(str(raw_html or ""))
    if m_scr:
        norm = normalize_mst(m_scr.group(1))
        if norm:
            return norm

    return None


def _collect_form_defaults(form_node: _Node) -> dict[str, str]:
    """Đọc các trường mặc định của `<form>` giống `new FormData(form)` của trình duyệt."""
    defaults: dict[str, str] = {}
    for el in form_node.iter_elements():
        if el.tag == "input":
            name = el.attr("name")
            if not name or "disabled" in el.attrs:
                continue
            itype = el.attr("type", "text").lower()
            if itype in ("submit", "button", "reset", "file", "image"):
                continue
            if itype in ("checkbox", "radio") and "checked" not in el.attrs:
                continue
            defaults[name] = el.attr("value")
        elif el.tag == "textarea":
            name = el.attr("name")
            if name and "disabled" not in el.attrs:
                defaults[name] = el.text()
        elif el.tag == "select":
            name = el.attr("name")
            if not name or "disabled" not in el.attrs:
                continue
            options = [ch for ch in el.iter_elements() if ch.tag == "option"]
            selected = next((o for o in options if "selected" in o.attrs), None)
            if selected is None and options:
                selected = options[0]
            defaults[name] = selected.attr("value") if selected is not None else ""
    return defaults


def parse_search_page_html(html: str) -> dict[str, Any]:
    """Phân tích trang `/tthc/tchs`: CSRF, form tra cứu TĐT/DVC, tên công ty, MST và danh mục tờ khai."""
    root = _parse_dom(html)
    elements = root.iter_elements()

    csrf_token = ""
    csrf_header = "X-XSRF-TOKEN"
    company_name = ""
    forms: dict[str, dict[str, Any]] = {}
    to_khai_options: list[dict[str, str]] = []
    captcha_img_src = ""

    for el in elements:
        if el.tag == "meta":
            name = el.attr("name").lower()
            if name == "csrf-token":
                csrf_token = el.attr("content")
            elif name == "csrf-header" and el.attr("content"):
                csrf_header = el.attr("content")
        elif el.tag == "form":
            fid = el.attr("id")
            if fid in ("form_search_tdt", "form-search-advanced"):
                forms[fid] = {
                    "id": fid,
                    "action": el.attr("action"),
                    "method": (el.attr("method") or "GET").upper(),
                    "defaults": _collect_form_defaults(el),
                }
        elif not company_name and "ten_dn" in el.classes():
            company_name = el.text()
        elif el.tag == "img" and not captcha_img_src:
            src_val = el.attr("src")
            img_id = el.attr("id").lower()
            if "captcha" in src_val.lower() or "captcha" in img_id:
                captcha_img_src = src_val

    # Trích danh sách mã tờ khai từ `#form_search_tdt [name=maToKhai_tdt]`
    tdt_form_node = next(
        (el for el in elements if el.tag == "form" and el.attr("id") == "form_search_tdt"),
        None,
    )
    if tdt_form_node is not None:
        sel_node = next(
            (el for el in tdt_form_node.iter_elements() if el.tag == "select" and el.attr("name") == "maToKhai_tdt"),
            None,
        )
        if sel_node is not None:
            for opt in sel_node.iter_elements():
                if opt.tag == "option":
                    val = opt.attr("value")
                    lbl = opt.text()
                    if val or lbl:
                        to_khai_options.append({"value": val, "label": lbl})

    ready = "form_search_tdt" in forms or "form-search-advanced" in forms
    mst = _extract_mst_from_dom(root, html)

    return {
        "ready": ready,
        "csrfToken": csrf_token,
        "csrfHeader": csrf_header,
        "company": company_name or None,
        "mst": mst,
        "forms": forms,
        "toKhai": to_khai_options,
        "captchaImgSrc": captcha_img_src,
    }


def parse_page_info(html_or_text: str) -> dict[str, Any] | None:
    """Đọc tổng số trang & tổng số bản ghi từ đoạn HTML trả về của htmx."""
    root = _parse_dom(html_or_text)
    body_text = root.text()
    m = _PAGE_INFO_RE.search(body_text)
    if not m:
        return None
    page_num = int(m.group(1)) if m.group(1) else None
    return {
        "page": page_num,
        "pages": int(m.group(2)),
        "total": int(m.group(3)),
    }


def has_captcha_error_text(html_or_text: str) -> bool:
    root = _parse_dom(html_or_text)
    return bool(_CAPTCHA_ERR_RE.search(root.text()))


def parse_search_results_html(html: str, source: str, page: int = 1) -> dict[str, Any]:
    """Phân tích bảng kết quả tra cứu hồ sơ thuế từ đoạn HTML trả về của TĐT/DVC."""
    src_key = str(source or "dvc").strip().lower()
    src = SOURCES.get(src_key)
    if not src:
        raise ValueError(f"Nguồn tra cứu không hợp lệ: {source}")

    root = _parse_dom(html)
    body_text = root.text()
    info_match = _PAGE_INFO_RE.search(body_text)
    page_info = (
        {
            "page": int(info_match.group(1)) if info_match.group(1) else None,
            "pages": int(info_match.group(2)),
            "total": int(info_match.group(3)),
        }
        if info_match
        else None
    )

    rows: list[dict[str, Any]] = []
    cols: dict[str, int] = src["cols"]

    for tbody in (el for el in root.iter_elements() if el.tag == "tbody"):
        for tr in tbody.children:
            if not isinstance(tr, _Node) or tr.tag != "tr":
                continue
            holder = next((el for el in tr.iter_elements() if el.attr("data-ma-ho-so")), None)
            if holder is None:
                continue
            cells = [ch.text() for ch in tr.children if isinstance(ch, _Node) and ch.tag in ("td", "th")]
            row: dict[str, Any] = {}
            for key, idx in cols.items():
                row[key] = cells[idx] if 0 <= idx < len(cells) else ""
            row["maHoSo"] = holder.attr("data-ma-ho-so")
            if not row.get("maGiaoDich"):
                row["maGiaoDich"] = row["maHoSo"]
            row["loai"] = holder.attr("data-loai") or src["default_loai"]
            row["source"] = src_key
            row["page"] = int(page)
            row["rejected"] = is_rejected_status(row.get("trangThai", ""))
            rows.append(row)

    return {
        "rows": rows,
        "pageInfo": page_info,
        "captchaError": page_info is None and bool(_CAPTCHA_ERR_RE.search(body_text)),
    }


def parse_detail_page_html(html: str, default_loai: str = "") -> dict[str, Any]:
    """Phân tích trang chi tiết hồ sơ `/tthc/tchs/files/detail/{maHoSo}` để lấy danh sách tệp tải."""
    root = _parse_dom(html)
    elements = root.iter_elements()

    def _field(label: str) -> str | None:
        for el in elements:
            if el.tag in ("label", "div", "td", "span") and el.text() == label and el.parent is not None:
                for sib in el.parent.iter_elements():
                    if sib.tag == "input":
                        val = sib.attr("value").strip()
                        if val:
                            return val
                    elif sib.tag == "textarea":
                        val = sib.text().strip()
                        if val:
                            return val
        return None

    files: list[dict[str, Any]] = []
    for el in elements:
        if el.tag != "a":
            continue
        onclick = el.attr("onclick")
        if not onclick:
            continue
        loai = el.attr("data-loaitracuu") or default_loai
        is_tdt = el.attr("data-is-thue-dien-tu").lower() == "true"
        if re.search(r"downloadHoSo\s*\(", onclick):
            fid = el.attr("data-mahoso")
            if fid:
                files.append({"kind": "hoso", "id": fid, "loai": loai, "tdt": is_tdt})
        elif re.search(r"downloadThongBao\s*\(", onclick):
            fid = el.attr("data-id")
            if fid:
                files.append({"kind": "thongbao", "id": fid, "loai": loai, "tdt": is_tdt})

    raw_mst = _field("Mã số thuế")
    det_mst = normalize_mst(raw_mst or "") or _extract_mst_from_dom(root, html) or raw_mst
    return {
        "mst": det_mst,
        "tenNNT": _field("Tên người nộp thuế"),
        "files": files,
    }
