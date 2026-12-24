import type { HosoRow, HosoSource, InvoiceRow, RiskLevel } from "../types";

/**
 * Chuẩn hóa Mã số thuế theo quy tắc kế toán gốc:
 * - Bỏ khoảng trắng
 * - Bỏ hậu tố `-ql` (không phân biệt hoa thường)
 * - MST 13 số chuẩn hóa thành `xxxxxxxxxx-xxx`
 */
export function normalizeMst(raw: string): string {
  const cleaned = String(raw || "")
    .trim()
    .replace(/\s+/g, "")
    .replace(/-ql$/i, "");
  if (/^\d{10}-\d{3}$/.test(cleaned)) return cleaned;
  if (/^\d{13}$/.test(cleaned)) return `${cleaned.slice(0, 10)}-${cleaned.slice(10)}`;
  if (/^\d{10}$/.test(cleaned)) return cleaned;
  return "";
}

/**
 * Định dạng tiền tệ VND canh cột (`tabular-nums`).
 */
export function formatVnd(amount: number): string {
  const n = Number.isFinite(amount) ? Math.round(amount) : 0;
  return new Intl.NumberFormat("vi-VN").format(n);
}

/**
 * Định dạng ngày ISO `YYYY-MM-DD` sang `DD/MM/YYYY` chuẩn kế toán Việt Nam.
 */
export function formatDateVn(iso: string): string {
  const m = String(iso || "").match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return iso || "—";
  return `${m[3]}/${m[2]}/${m[1]}`;
}

export type DatePreset = "this_month" | "last_month" | "this_quarter" | "last_quarter";

function toIsoDate(year: number, monthIndex: number, day: number): string {
  const d = new Date(Date.UTC(year, monthIndex, day));
  return d.toISOString().slice(0, 10);
}

function lastDayOfMonth(year: number, monthIndex: number): number {
  return new Date(Date.UTC(year, monthIndex + 1, 0)).getUTCDate();
}

/**
 * Tính khoảng ngày nhanh (Tháng này, Tháng trước, Quý này, Quý trước) dựa trên ngày mốc.
 */
export function getDatePresetRange(
  preset: DatePreset,
  anchor: Date = new Date(),
): { fromDate: string; toDate: string } {
  const y = anchor.getUTCFullYear();
  const m = anchor.getUTCMonth();

  if (preset === "this_month") {
    return {
      fromDate: toIsoDate(y, m, 1),
      toDate: toIsoDate(y, m, lastDayOfMonth(y, m)),
    };
  }
  if (preset === "last_month") {
    const prevY = m === 0 ? y - 1 : y;
    const prevM = m === 0 ? 11 : m - 1;
    return {
      fromDate: toIsoDate(prevY, prevM, 1),
      toDate: toIsoDate(prevY, prevM, lastDayOfMonth(prevY, prevM)),
    };
  }
  const currentQ = Math.floor(m / 3);
  if (preset === "this_quarter") {
    const startM = currentQ * 3;
    const endM = startM + 2;
    return {
      fromDate: toIsoDate(y, startM, 1),
      toDate: toIsoDate(y, endM, lastDayOfMonth(y, endM)),
    };
  }
  const prevQ = currentQ === 0 ? 3 : currentQ - 1;
  const prevQY = currentQ === 0 ? y - 1 : y;
  const startM = prevQ * 3;
  const endM = startM + 2;
  return {
    fromDate: toIsoDate(prevQY, startM, 1),
    toDate: toIsoDate(prevQY, endM, lastDayOfMonth(prevQY, endM)),
  };
}

/**
 * Kiểm tra khoảng tra cứu không vượt quá 366 ngày (tối đa 12 tháng theo quy định cổng Thuế).
 */
export function validateMax12Months(fromDate: string, toDate: string): { ok: boolean; error: string } {
  if (!fromDate || !toDate) {
    return { ok: false, error: "Vui lòng chọn đầy đủ ngày bắt đầu và ngày kết thúc." };
  }
  const start = Date.parse(`${fromDate}T00:00:00Z`);
  const end = Date.parse(`${toDate}T00:00:00Z`);
  if (Number.isNaN(start) || Number.isNaN(end)) {
    return { ok: false, error: "Định dạng ngày không hợp lệ." };
  }
  if (end < start) {
    return { ok: false, error: "Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu." };
  }
  const diffDays = Math.floor((end - start) / 86_400_000) + 1;
  if (diffDays > 366) {
    return { ok: false, error: "Khoảng thời gian tra cứu tối đa là 12 tháng (366 ngày)." };
  }
  return { ok: true, error: "" };
}

export interface InvoiceKpiSummary {
  totalCount: number;
  greenCount: number;
  yellowCount: number;
  redCount: number;
  totalAmount: number;
  totalTax: number;
}

/**
 * Tổng hợp 4 thẻ KPI chính từ danh sách hóa đơn hiện tại.
 */
export function computeInvoiceKpis(rows: InvoiceRow[]): InvoiceKpiSummary {
  let greenCount = 0;
  let yellowCount = 0;
  let redCount = 0;
  let totalAmount = 0;
  let totalTax = 0;

  for (const r of rows) {
    if (r.riskLevel === "red") redCount += 1;
    else if (r.riskLevel === "yellow") yellowCount += 1;
    else greenCount += 1;
    totalAmount += Number(r.tgtttbso) || 0;
    totalTax += Number(r.tgtthue) || 0;
  }

  return {
    totalCount: rows.length,
    greenCount,
    yellowCount,
    redCount,
    totalAmount,
    totalTax,
  };
}

/**
 * Lọc danh sách hóa đơn theo mức độ rủi ro (3 cấp Đỏ/Vàng/Xanh) và từ khóa tìm kiếm tức thì.
 */
export function filterInvoices(
  rows: InvoiceRow[],
  riskFilter: "all" | RiskLevel,
  searchQuery: string,
  adjOnly = false,
): InvoiceRow[] {
  const q = String(searchQuery || "").trim().toLowerCase();
  return rows.filter((r) => {
    if (riskFilter !== "all" && r.riskLevel !== riskFilter) return false;
    if (adjOnly && ![2, 3, 4, 5].includes(r.tthai)) return false;
    if (!q) return true;
    return (
      r.shdon.toLowerCase().includes(q) ||
      r.khhdon.toLowerCase().includes(q) ||
      r.partnerMst.toLowerCase().includes(q) ||
      r.partnerName.toLowerCase().includes(q) ||
      r.mstCty.toLowerCase().includes(q) ||
      r.riskReasons.some((reason) => reason.toLowerCase().includes(q))
    );
  });
}

export function getInvoiceStatusText(tthai: number): string {
  switch (tthai) {
    case 1:
      return "Hóa đơn mới";
    case 2:
      return "Hóa đơn thay thế";
    case 3:
      return "Hóa đơn điều chỉnh";
    case 4:
      return "Đã bị thay thế";
    case 5:
      return "Đã bị điều chỉnh";
    case 6:
      return "Đã bị hủy";
    default:
      return `Trạng thái ${tthai}`;
  }
}

export function getRiskLabel(level: RiskLevel): string {
  if (level === "red") return "Kiểm tra ngay";
  if (level === "yellow") return "Lưu ý";
  return "Hợp lệ";
}

/**
 * Tạo bộ dữ liệu mẫu xác định (deterministic) 5.000 hóa đơn phục vụ kiểm chứng
 * Virtual Scroll 60fps trên chế độ xem trước trình duyệt.
 */
export function generatePreviewInvoices(mstCty: string, count = 5000): InvoiceRow[] {
  const partners = [
    { mst: "0301458921", name: "Công ty TNHH Thiết bị Văn phòng Thành Công" },
    { mst: "0102874190", name: "Công ty CP Vật liệu Xây dựng Hồng Hà" },
    { mst: "0314892014", name: "Công ty TNHH Thương mại Dịch vụ Minh Châu" },
    { mst: "0106529384", name: "Tổng Công ty Viễn thông & Hạ tầng Số VN" },
    { mst: "0309912457", name: "Công ty TNHH Logistics Nam Việt" },
    { mst: "0108341209", name: "Công ty TNHH Dược phẩm & Thiết bị Y tế An Khang" },
    { mst: "0312045781", name: "Công ty CP Bao bì & In ấn Phương Đông" },
    { mst: "0104471923", name: "Công ty TNHH Công nghệ Phần mềm Sao Việt" },
  ];
  const series = ["C25TAA", "C25TBB", "K25TMC", "C25MTT"];
  const rows: InvoiceRow[] = new Array(count);

  for (let i = 0; i < count; i += 1) {
    const partner = partners[i % partners.length];
    const day = String((i % 28) + 1).padStart(2, "0");
    const month = String(((i >> 3) % 6) + 7).padStart(2, "0");
    const subtotal = ((i % 45) + 1) * 420_000 + ((i * 7919) % 900_000);
    const vatRate = i % 5 === 0 ? 0.08 : 0.1;
    const tax = Math.round(subtotal * vatRate);
    const total = subtotal + tax;

    let tthai = 1;
    let riskLevel: RiskLevel = "green";
    const riskReasons: string[] = [];

    if (i % 97 === 0) {
      tthai = 6;
      riskLevel = "red";
      riskReasons.push("Hóa đơn đã bị hủy sau thời điểm kê khai");
    } else if (i % 73 === 0) {
      tthai = 4;
      riskLevel = "red";
      riskReasons.push("Lệch tổng tiền thanh toán giữa JSON cổng Thuế và XML gốc (chênh 250.000đ)");
    } else if (i % 131 === 0) {
      riskLevel = "red";
      riskReasons.push("MST người bán nằm trong danh sách doanh nghiệp rủi ro (BHP)");
    } else if (i % 29 === 0) {
      tthai = 3;
      riskLevel = "yellow";
      riskReasons.push("Hóa đơn điều chỉnh — cần đối chiếu hóa đơn gốc");
    } else if (total >= 5_000_000 && i % 17 === 0) {
      riskLevel = "yellow";
      riskReasons.push("Giá trị ≥ 5.000.000đ (từ 01/07/2025) — bắt buộc thanh toán không dùng tiền mặt (TK 331)");
    } else if (i % 61 === 0) {
      riskLevel = "yellow";
      riskReasons.push("Hóa đơn không mã cơ quan Thuế (ttxly = 6) — dùng mẫu Trống đồng dự phòng");
    }

    rows[i] = {
      id: `inv-${mstCty}-${String(i + 1).padStart(5, "0")}`,
      mstCty,
      kind: "purchase",
      form: i % 8 === 0 ? "pos" : "hddt",
      khmshdon: "1",
      khhdon: series[i % series.length],
      shdon: String(100000 + count - i).padStart(7, "0"),
      tdlap: `2025-${month}-${day}`,
      partnerMst: partner.mst,
      partnerName: partner.name,
      tgtcthue: subtotal,
      tgtthue: tax,
      tgtttbso: total,
      tthai,
      ttxly: i % 61 === 0 ? 6 : 5,
      accountCode: total >= 5_000_000 ? "331" : "1111",
      riskLevel,
      riskReasons,
    };
  }
  return rows;
}

export const HOSO_SPLIT_DATE = "2025-07-01";
export const HOSO_TDT_MIN_DATE = "2000-01-01";
export const HOSO_TDT_MAX_DATE = "2025-06-30";

export interface HosoDatePresetItem {
  key: string;
  label: string;
  fromDate: string;
  toDate: string;
}

/**
 * Bộ mốc chọn nhanh riêng cho từng nguồn DVC (≥ 01/07/2025) và Thuế điện tử (< 01/07/2025),
 * kế thừa chính xác từ `panels/hoso/panel-hoso.js`.
 */
export function getHosoDatePresets(
  source: HosoSource,
  anchor: Date = new Date(),
): HosoDatePresetItem[] {
  const y = anchor.getUTCFullYear();
  const m = anchor.getUTCMonth();
  const q = Math.floor(m / 3);
  const todayIso = toIsoDate(y, m, anchor.getUTCDate());

  const min = source === "tdt" ? HOSO_TDT_MIN_DATE : HOSO_SPLIT_DATE;
  const max = source === "tdt" ? HOSO_TDT_MAX_DATE : todayIso;

  const prevMonthY = m === 0 ? y - 1 : y;
  const prevMonthM = m === 0 ? 11 : m - 1;
  const prevQ = q === 0 ? 3 : q - 1;
  const prevQY = q === 0 ? y - 1 : y;

  const raw: HosoDatePresetItem[] =
    source === "tdt"
      ? [
          { key: "h1", label: "6 tháng đầu 2025", fromDate: "2025-01-01", toDate: "2025-06-30" },
          { key: "q2", label: "Quý 2/2025", fromDate: "2025-04-01", toDate: "2025-06-30" },
          { key: "y2024", label: "Năm 2024", fromDate: "2024-01-01", toDate: "2024-12-31" },
          { key: "y2023", label: "Năm 2023", fromDate: "2023-01-01", toDate: "2023-12-31" },
        ]
      : [
          { key: "thisMonth", label: "Tháng này", fromDate: toIsoDate(y, m, 1), toDate: todayIso },
          {
            key: "lastMonth",
            label: "Tháng trước",
            fromDate: toIsoDate(prevMonthY, prevMonthM, 1),
            toDate: toIsoDate(prevMonthY, prevMonthM, lastDayOfMonth(prevMonthY, prevMonthM)),
          },
          {
            key: "lastQuarter",
            label: "Quý trước",
            fromDate: toIsoDate(prevQY, prevQ * 3, 1),
            toDate: toIsoDate(prevQY, prevQ * 3 + 2, lastDayOfMonth(prevQY, prevQ * 3 + 2)),
          },
          { key: "thisYear", label: "Năm nay", fromDate: toIsoDate(y, 0, 1), toDate: todayIso },
        ];

  const seen = new Set<string>();
  return raw
    .map((p) => {
      const fromDate = p.fromDate < min ? min : p.fromDate;
      const toDate = p.toDate > max ? max : p.toDate;
      return { ...p, fromDate, toDate };
    })
    .filter((p) => {
      if (p.fromDate > p.toDate) return false;
      if (source === "dvc") return true;
      const sig = `${p.fromDate},${p.toDate}`;
      if (seen.has(sig)) return false;
      seen.add(sig);
      return true;
    });
}

/**
 * Kiểm tra hợp lệ khoảng ngày tra cứu Hồ sơ thuế (mốc 01/07/2025 & tối đa 12 tháng).
 */
export function validateHosoDateRange(
  source: HosoSource,
  fromDate: string,
  toDate: string,
  todayIso?: string,
): { ok: boolean; error: string } {
  const baseCheck = validateMax12Months(fromDate, toDate);
  if (!baseCheck.ok) return baseCheck;

  const maxDvc = todayIso || new Date().toISOString().slice(0, 10);
  if (source === "dvc") {
    if (fromDate < HOSO_SPLIT_DATE) {
      return { ok: false, error: "Nguồn DVC chỉ lưu hồ sơ nộp từ 01/07/2025 trở đi." };
    }
    if (toDate > maxDvc) {
      return { ok: false, error: `Nguồn DVC chỉ tra cứu đến ngày ${formatDateVn(maxDvc)}.` };
    }
  } else {
    if (fromDate < HOSO_TDT_MIN_DATE) {
      return { ok: false, error: "Nguồn Thuế điện tử chỉ tra cứu từ 01/01/2000 trở đi." };
    }
    if (toDate > HOSO_TDT_MAX_DATE) {
      return {
        ok: false,
        error: "Nguồn Thuế điện tử cũ chỉ áp dụng cho hồ sơ nộp trước 01/07/2025.",
      };
    }
  }
  return { ok: true, error: "" };
}

export const HOSO_DECLARATION_TYPES = [
  { code: "ALL", label: "Tất cả loại tờ khai" },
  { code: "01/GTGT", label: "01/GTGT — Tờ khai thuế Giá trị gia tăng (TT80/2021)" },
  { code: "05/KK-TNCN", label: "05/KK-TNCN — Tờ khai khấu trừ thuế TNCN" },
  { code: "05/QTT-TNCN", label: "05/QTT-TNCN — Tờ khai quyết toán thuế TNCN" },
  { code: "03/TNDN", label: "03/TNDN — Tờ khai quyết toán thuế TNDN" },
  { code: "BCTC-TT200", label: "BCTC — Báo cáo tài chính theo Thông tư 200" },
  { code: "BCTC-TT133", label: "BCTC — Báo cáo tài chính theo Thông tư 133" },
  { code: "01/CNKD", label: "01/CNKD — Tờ khai thuế đối với Hộ kinh doanh" },
];

export function generatePreviewHoso(source: HosoSource): HosoRow[] {
  if (source === "tdt") {
    return [
      {
        id: "tdt-1",
        maGiaoDich: "1102025041891204",
        soThongBao: "TB-2025-0418-01",
        tenToKhai: "01/GTGT — Tờ khai thuế Giá trị gia tăng (TT80/2021)",
        maToKhai: "01/GTGT",
        kyKeKhai: "Quý 1/2025",
        ngayNop: "2025-04-18",
        trangThai: "Cơ quan thuế chấp nhận hồ sơ khai thuế điện tử",
        source: "tdt",
        page: 1,
        hasThongBao: true,
      },
      {
        id: "tdt-2",
        maGiaoDich: "1102025032874511",
        soThongBao: "TB-2025-0328-02",
        tenToKhai: "03/TNDN — Tờ khai quyết toán thuế TNDN",
        maToKhai: "03/TNDN",
        kyKeKhai: "Năm 2024",
        ngayNop: "2025-03-28",
        trangThai: "Cơ quan thuế chấp nhận hồ sơ khai thuế điện tử",
        source: "tdt",
        page: 1,
        hasThongBao: true,
      },
      {
        id: "tdt-3",
        maGiaoDich: "1102025032590112",
        soThongBao: "TB-2025-0325-09",
        tenToKhai: "05/QTT-TNCN — Tờ khai quyết toán thuế TNCN",
        maToKhai: "05/QTT-TNCN",
        kyKeKhai: "Năm 2024",
        ngayNop: "2025-03-25",
        trangThai: "Cơ quan thuế không chấp nhận hồ sơ khai thuế điện tử",
        source: "tdt",
        page: 1,
        hasThongBao: true,
      },
    ];
  }
  return [
    {
      id: "dvc-1",
      maGiaoDich: "2025072400182941",
      soThongBao: "0001849201/TB-TĐT",
      tenToKhai: "01/GTGT — Tờ khai thuế Giá trị gia tăng (TT80/2021)",
      maToKhai: "01/GTGT",
      kyKeKhai: "Quý 2/2025",
      ngayNop: "2025-07-24",
      trangThai: "Được chấp nhận",
      source: "dvc",
      page: 1,
      hasThongBao: true,
    },
    {
      id: "dvc-2",
      maGiaoDich: "2025072400183102",
      soThongBao: "0001849315/TB-TĐT",
      tenToKhai: "05/KK-TNCN — Tờ khai khấu trừ thuế TNCN",
      maToKhai: "05/KK-TNCN",
      kyKeKhai: "Quý 2/2025",
      ngayNop: "2025-07-24",
      trangThai: "Được chấp nhận",
      source: "dvc",
      page: 1,
      hasThongBao: true,
    },
    {
      id: "dvc-3",
      maGiaoDich: "2025102100991420",
      soThongBao: "0002190441/TB-TĐT",
      tenToKhai: "01/GTGT — Tờ khai thuế Giá trị gia tăng (TT80/2021)",
      maToKhai: "01/GTGT",
      kyKeKhai: "Quý 3/2025",
      ngayNop: "2025-10-21",
      trangThai: "Được chấp nhận",
      source: "dvc",
      page: 2,
      hasThongBao: true,
    },
    {
      id: "dvc-4",
      maGiaoDich: "2025101900810022",
      soThongBao: "0002180094/TB-TĐT",
      tenToKhai: "01/GTGT — Tờ khai thuế Giá trị gia tăng (TT80/2021)",
      maToKhai: "01/GTGT",
      kyKeKhai: "Quý 3/2025 (Bản nháp sai chữ ký)",
      ngayNop: "2025-10-19",
      trangThai: "Từ chối tiếp nhận",
      source: "dvc",
      page: 2,
      hasThongBao: true,
    },
  ];
}
