import React, { useEffect, useMemo, useRef, useState } from "react";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  AlertTriangle,
  Check,
  Copy,
  ReceiptText,
  Search,
  ShieldAlert,
  ShieldCheck,
  Square,
  X,
} from "lucide-react";
import type {
  AppSettings,
  BatchProgressItem,
  CompanyRecord,
  HddtRunOptions,
  InvoiceForm,
  InvoiceKindSelection,
  InvoiceRow,
  RiskLevel,
} from "../types";
import {
  computeInvoiceKpis,
  filterInvoices,
  formatDateVn,
  formatVnd,
  getDatePresetRange,
  getInvoiceStatusText,
  getRiskLabel,
  validateMax12Months,
  type DatePreset,
} from "../utils/accounting";

interface HddtViewProps {
  companies: CompanyRecord[];
  activeMst: string;
  selectedMsts: string[];
  invoices: InvoiceRow[];
  loadingInvoices: boolean;
  settings: AppSettings;
  isRunning: boolean;
  runProgress: { percent: number; message: string; logs: string[] };
  batchSummary: BatchProgressItem[];
  runTriggerSignal: number;
  onStartRun: (options: HddtRunOptions) => void;
  onStopRun: () => void;
  onGoToCompanies: () => void;
  onOpenOutputDir?: (folderPath: string) => void;
}

export const HddtView: React.FC<HddtViewProps> = ({
  companies,
  activeMst,
  selectedMsts,
  invoices,
  loadingInvoices,
  settings,
  isRunning,
  runProgress,
  batchSummary,
  runTriggerSignal,
  onStartRun,
  onStopRun,
  onGoToCompanies,
  onOpenOutputDir,
}) => {
  const initialRange = useMemo(() => getDatePresetRange("this_quarter"), []);
  const [fromDate, setFromDate] = useState(initialRange.fromDate);
  const [toDate, setToDate] = useState(initialRange.toDate);
  const [activePreset, setActivePreset] = useState<DatePreset | null>("this_quarter");
  const [kind, setKind] = useState<InvoiceKindSelection>("both");
  const [form, setForm] = useState<InvoiceForm>("hddt");
  const [adjOnly, setAdjOnly] = useState(false);

  const [exportExcel, setExportExcel] = useState(true);
  const [exportXml, setExportXml] = useState(true);
  const [exportHtml, setExportHtml] = useState(false);
  const [exportPdf, setExportPdf] = useState(true);
  const [mergePdf, setMergePdf] = useState(true);
  const [pdfScaleMode, setPdfScaleMode] = useState<"fixed_53" | "auto_fit">(settings.pdfScaleMode);
  const [pdfInsertBlankDuplex, setPdfInsertBlankDuplex] = useState(settings.pdfInsertBlankDuplex);

  const [riskFilter, setRiskFilter] = useState<"all" | RiskLevel>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [dateError, setDateError] = useState("");
  const [selectedInvoice, setSelectedInvoice] = useState<InvoiceRow | null>(null);
  const [copiedField, setCopiedField] = useState<string>("");

  const parentRef = useRef<HTMLDivElement | null>(null);
  const lastSignalRef = useRef<number>(runTriggerSignal);

  const kpis = useMemo(() => computeInvoiceKpis(invoices), [invoices]);
  const filteredRows = useMemo(
    () => filterInvoices(invoices, riskFilter, searchQuery, adjOnly),
    [invoices, riskFilter, searchQuery, adjOnly],
  );

  const rowVirtualizer = useVirtualizer({
    count: filteredRows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 44,
    overscan: 14,
  });

  const applyPreset = (preset: DatePreset) => {
    const range = getDatePresetRange(preset);
    setFromDate(range.fromDate);
    setToDate(range.toDate);
    setActivePreset(preset);
    setDateError("");
  };

  const triggerDownload = () => {
    const check = validateMax12Months(fromDate, toDate);
    if (!check.ok) {
      setDateError(check.error);
      return;
    }
    setDateError("");
    const targetMsts = selectedMsts.length > 0 ? selectedMsts : activeMst ? [activeMst] : [];
    onStartRun({
      selectedMsts: targetMsts,
      fromDate,
      toDate,
      kind,
      form,
      adjOnly,
      exportExcel,
      exportXml,
      exportHtml,
      exportPdf,
      mergePdf,
      pdfScaleMode,
      pdfInsertBlankDuplex,
    });
  };

  // Nối trực tiếp nút hành động chính trên TopBar vào cấu hình lọc hiện tại của màn hình HĐĐT
  useEffect(() => {
    if (runTriggerSignal !== lastSignalRef.current) {
      lastSignalRef.current = runTriggerSignal;
      triggerDownload();
    }
  });

  const copyValue = async (key: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedField(key);
      window.setTimeout(() => setCopiedField(""), 1500);
    } catch {
      setCopiedField("");
    }
  };

  const activeCompany = companies.find((c) => c.mst === activeMst);
  const targetCount = selectedMsts.length > 0 ? selectedMsts.length : activeMst ? 1 : 0;

  const pct = (count: number) =>
    kpis.totalCount > 0 ? ((count / kpis.totalCount) * 100).toFixed(1).replace(".", ",") : "0,0";
  const greenPct = kpis.totalCount > 0 ? (kpis.greenCount / kpis.totalCount) * 100 : 0;
  const yellowPct = kpis.totalCount > 0 ? (kpis.yellowCount / kpis.totalCount) * 100 : 0;
  const redPct = kpis.totalCount > 0 ? (kpis.redCount / kpis.totalCount) * 100 : 0;

  return (
    <div className="mx-auto flex h-full w-full max-w-[1440px] flex-col gap-5 p-6">
      {/* 1. Dải 4 thẻ KPI tương tác (bấm vào từng thẻ để lọc nhanh bảng 5.000 dòng) */}
      <section aria-label="Tổng quan hóa đơn điện tử" className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <button
          type="button"
          onClick={() => setRiskFilter("all")}
          className={`rounded-xl border bg-white px-5 py-4 text-left shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-colors ${
            riskFilter === "all"
              ? "border-[#0B6BCB] ring-1 ring-[#0B6BCB]/25"
              : "border-[#E2E8F0] hover:border-[#CBD5E1]"
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#475569]">Tổng hóa đơn kỳ này</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
              <ReceiptText className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[26px] leading-none font-bold text-[#0F172A] tabular-nums">
            {formatVnd(kpis.totalCount)}
          </div>
          <div className="mt-2 font-mono text-xs font-medium text-[#64748B] tabular-nums">
            Tổng tiền: {formatVnd(kpis.totalAmount)} đ
          </div>
        </button>

        <button
          type="button"
          onClick={() => setRiskFilter("green")}
          className={`rounded-xl border bg-white px-5 py-4 text-left shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-colors ${
            riskFilter === "green"
              ? "border-[#16A34A] ring-1 ring-[#16A34A]/25"
              : "border-[#E2E8F0] hover:border-[#CBD5E1]"
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#475569]">Hợp lệ · Khớp XML</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#F0FDF4] text-[#16A34A]">
              <ShieldCheck className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-mono text-[26px] leading-none font-bold text-[#16A34A] tabular-nums">
              {formatVnd(kpis.greenCount)}
            </span>
            <span className="font-mono text-xs font-semibold text-[#15803D] tabular-nums">
              {pct(kpis.greenCount)}%
            </span>
          </div>
          <div className="mt-2 text-xs text-[#64748B]">Sẵn sàng hạch toán &amp; kê khai</div>
        </button>

        <button
          type="button"
          onClick={() => setRiskFilter("yellow")}
          className={`rounded-xl border bg-white px-5 py-4 text-left shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-colors ${
            riskFilter === "yellow"
              ? "border-[#D97706] ring-1 ring-[#D97706]/25"
              : "border-[#E2E8F0] hover:border-[#CBD5E1]"
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#475569]">Lưu ý kiểm tra</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FFFBEB] text-[#D97706]">
              <AlertTriangle className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-mono text-[26px] leading-none font-bold text-[#D97706] tabular-nums">
              {formatVnd(kpis.yellowCount)}
            </span>
            <span className="font-mono text-xs font-semibold text-[#B45309] tabular-nums">
              {pct(kpis.yellowCount)}%
            </span>
          </div>
          <div className="mt-2 text-xs text-[#64748B]">Mốc thanh toán 5tr · HĐ điều chỉnh</div>
        </button>

        <button
          type="button"
          onClick={() => setRiskFilter("red")}
          className={`rounded-xl border bg-white px-5 py-4 text-left shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-colors ${
            riskFilter === "red"
              ? "border-[#DC2626] ring-1 ring-[#DC2626]/25"
              : "border-[#E2E8F0] hover:border-[#CBD5E1]"
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[#475569]">Cảnh báo Đỏ</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FEF2F2] text-[#DC2626]">
              <ShieldAlert className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="font-mono text-[26px] leading-none font-bold text-[#DC2626] tabular-nums">
              {formatVnd(kpis.redCount)}
            </span>
            <span className="font-mono text-xs font-semibold text-[#B91C1C] tabular-nums">
              {pct(kpis.redCount)}%
            </span>
          </div>
          <div className="mt-2 text-xs text-[#64748B]">Hủy · Lệch tiền XML · Rủi ro BHP</div>
        </button>
      </section>

      {/* 2. Khu vực cấu hình kỳ tải & định dạng kết xuất */}
      <section
        aria-label="Cấu hình tải và xuất hóa đơn"
        className="rounded-xl border border-[#E2E8F0] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      >
        <div className="flex flex-col gap-3 border-b border-[#F1F5F9] pb-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              {/* Bộ chuyển Mua vào / Bán ra / Cả 2 */}
              <div className="inline-flex rounded-lg bg-[#F1F5F9] p-1" role="group" aria-label="Loại hóa đơn">
                <button
                  type="button"
                  onClick={() => setKind("both")}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                    kind === "both" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  Cả 2
                </button>
                <button
                  type="button"
                  onClick={() => setKind("purchase")}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                    kind === "purchase" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  Mua vào
                </button>
                <button
                  type="button"
                  onClick={() => setKind("sale")}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                    kind === "sale" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  Bán ra
                </button>
              </div>

              {/* Hình thức HĐĐT / Máy tính tiền */}
              <div className="inline-flex rounded-lg bg-[#F1F5F9] p-1" role="group" aria-label="Hình thức hóa đơn">
                <button
                  type="button"
                  onClick={() => setForm("hddt")}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                    form === "hddt" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  HĐĐT
                </button>
                <button
                  type="button"
                  onClick={() => setForm("pos")}
                  className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap ${
                    form === "pos" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  Máy tính tiền
                </button>
              </div>

              {/* Khoảng ngày */}
              <div className="flex items-center gap-1.5">
                <label className="sr-only" htmlFor="hddt-from-date">
                  Từ ngày
                </label>
                <input
                  id="hddt-from-date"
                  type="date"
                  value={fromDate}
                  onChange={(e) => {
                    setFromDate(e.target.value);
                    setActivePreset(null);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-2 font-mono text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
                />
                <span className="text-xs text-[#64748B]">đến</span>
                <label className="sr-only" htmlFor="hddt-to-date">
                  Đến ngày
                </label>
                <input
                  id="hddt-to-date"
                  type="date"
                  value={toDate}
                  onChange={(e) => {
                    setToDate(e.target.value);
                    setActivePreset(null);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-2 font-mono text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
                />
              </div>
            </div>

            {/* Tóm tắt Multi-MST & Nút Dừng / Đối chiếu nhanh */}
            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={onGoToCompanies}
                className="text-xs font-semibold text-[#0B6BCB] hover:underline whitespace-nowrap"
              >
                {selectedMsts.length > 1
                  ? `Lô Multi-MST: ${selectedMsts.length} công ty`
                  : activeCompany
                    ? `${activeCompany.entityType === "HKD" ? "Hộ KD" : "Doanh nghiệp"} · ${activeCompany.mst}`
                    : "Chọn công ty"}
              </button>

              {isRunning ? (
                <button
                  type="button"
                  onClick={onStopRun}
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-[#DC2626] px-4 text-xs font-semibold text-white transition-colors hover:bg-[#B91C1C] whitespace-nowrap"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                  Dừng ngay
                </button>
              ) : (
                <button
                  type="button"
                  onClick={triggerDownload}
                  disabled={targetCount === 0}
                  className="inline-flex h-9 items-center rounded-lg border border-[#0B6BCB] bg-[#EFF6FF] px-3.5 text-xs font-semibold text-[#0B6BCB] transition-colors hover:bg-[#DBEAFE] disabled:opacity-50 whitespace-nowrap"
                >
                  {selectedMsts.length > 1 ? `Chạy lô ${selectedMsts.length} công ty` : "Tải & Đối chiếu ngay"}
                </button>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-1 text-[11.5px] font-medium text-[#64748B]">Chọn nhanh kỳ:</span>
              {(
                [
                  ["this_month", "Tháng này"],
                  ["last_month", "Tháng trước"],
                  ["this_quarter", "Quý này"],
                  ["last_quarter", "Quý trước"],
                ] as Array<[DatePreset, string]>
              ).map(([preset, label]) => {
                const isActive = activePreset === preset;
                return (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => applyPreset(preset)}
                    className={`h-7 rounded-md border px-2.5 text-xs font-medium transition-colors whitespace-nowrap ${
                      isActive
                        ? "border-[#0B6BCB] bg-[#EFF6FF] font-semibold text-[#0B6BCB]"
                        : "border-[#E2E8F0] bg-[#F8FAFC] text-[#475569] hover:border-[#CBD5E1] hover:bg-white hover:text-[#0F172A]"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>

            <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-[#475569]">
              <input
                type="checkbox"
                checked={adjOnly}
                onChange={(e) => setAdjOnly(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>Chỉ lọc HĐ điều chỉnh / thay thế</span>
            </label>
          </div>
        </div>

        {/* Hàng 2: Tùy chọn xuất file kế toán & in PDF Trống đồng */}
        <div className="mt-3.5 flex flex-wrap items-center justify-between gap-4 text-xs text-[#334155]">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            <span className="text-[11.5px] font-semibold text-[#64748B]">Kết xuất:</span>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium">
              <input
                type="checkbox"
                checked={exportExcel}
                onChange={(e) => setExportExcel(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>Excel 11 sheet</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium">
              <input
                type="checkbox"
                checked={exportXml}
                onChange={(e) => setExportXml(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>XML gốc</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium">
              <input
                type="checkbox"
                checked={exportHtml}
                onChange={(e) => setExportHtml(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>HTML</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium">
              <input
                type="checkbox"
                checked={exportPdf}
                onChange={(e) => setExportPdf(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>PDF Trống đồng</span>
            </label>
            {exportPdf && (
              <>
                <select
                  aria-label="Tỷ lệ in PDF Trống đồng"
                  value={pdfScaleMode}
                  onChange={(e) => setPdfScaleMode(e.target.value as "fixed_53" | "auto_fit")}
                  className="h-8 rounded-md border border-[#CBD5E1] bg-[#F8FAFC] pr-7 pl-2.5 text-xs font-medium text-[#0F172A]"
                >
                  <option value="fixed_53">Tỷ lệ cố định 53%</option>
                  <option value="auto_fit">Auto-Fit thông minh</option>
                </select>
                <label className="inline-flex cursor-pointer items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    checked={mergePdf}
                    onChange={(e) => setMergePdf(e.target.checked)}
                    className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                  />
                  <span>Gộp PDF kẹp sổ (Bookmarks)</span>
                </label>
                {mergePdf && (
                  <label className="inline-flex cursor-pointer items-center gap-2 text-[#475569]">
                    <input
                      type="checkbox"
                      checked={pdfInsertBlankDuplex}
                      onChange={(e) => setPdfInsertBlankDuplex(e.target.checked)}
                      className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                    />
                    <span>Chèn trang trắng in 2 mặt</span>
                  </label>
                )}
              </>
            )}
          </div>
        </div>

        {dateError && (
          <div role="alert" className="mt-3 text-xs font-semibold text-[#DC2626]">
            {dateError}
          </div>
        )}

        {/* Thanh tiến độ & bảng tổng kết lô Multi-MST */}
        {(isRunning || runProgress.percent > 0 || batchSummary.length > 0) && (
          <div className="mt-4 border-t border-[#E2E8F0] pt-4">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-[#0F172A]">{runProgress.message}</span>
              <span className="font-mono font-semibold text-[#0B6BCB] tabular-nums">
                {runProgress.percent}%
              </span>
            </div>
            <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-[#E2E8F0]">
              <div
                className="h-full rounded-full bg-[#0B6BCB] transition-all duration-150"
                style={{ width: `${Math.min(100, Math.max(0, runProgress.percent))}%` }}
              />
            </div>

            {batchSummary.length > 0 && (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-[#E2E8F0] text-[#64748B]">
                      <th className="py-1.5 font-medium">MST</th>
                      <th className="py-1.5 font-medium">Công ty</th>
                      <th className="py-1.5 font-medium">Trạng thái</th>
                      <th className="py-1.5 text-right font-medium">Đã tải</th>
                      <th className="py-1.5 text-right font-medium">Cảnh báo Đỏ</th>
                      <th className="py-1.5 pl-4 font-medium">Ghi chú</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#F1F5F9]">
                    {batchSummary.map((item) => (
                      <tr key={item.mst}>
                        <td className="py-1.5 font-mono tabular-nums whitespace-nowrap">{item.mst}</td>
                        <td className="py-1.5 font-medium text-[#0F172A]">{item.name}</td>
                        <td className="py-1.5 whitespace-nowrap">
                          <span
                            className={
                              item.status === "done"
                                ? "font-semibold text-[#16A34A]"
                                : item.status === "attention"
                                  ? "font-semibold text-[#DC2626]"
                                  : item.status === "stopped"
                                    ? "font-semibold text-[#D97706]"
                                    : item.status === "running"
                                      ? "font-semibold text-[#0B6BCB]"
                                      : "text-[#64748B]"
                            }
                          >
                            {item.status === "done"
                              ? "Hoàn tất"
                              : item.status === "attention"
                                ? "Cần can thiệp"
                                : item.status === "stopped"
                                  ? "Đã dừng"
                                  : item.status === "running"
                                    ? "Đang xử lý..."
                                    : "Đang chờ"}
                          </span>
                        </td>
                        <td className="py-1.5 text-right font-mono tabular-nums">
                          {formatVnd(item.downloadedCount)}
                        </td>
                        <td className="py-1.5 text-right font-mono text-[#DC2626] tabular-nums">
                          {item.redCount}
                        </td>
                        <td className="py-1.5 pl-4 text-[#475569]">
                          <span>{item.note}</span>
                          {item.status === "done" && item.outputDir && onOpenOutputDir && (
                            <button
                              type="button"
                              onClick={() => onOpenOutputDir(item.outputDir!)}
                              className="ml-2 font-semibold text-[#0B6BCB] hover:underline whitespace-nowrap"
                            >
                              Mở thư mục
                            </button>
                          )}
                          {item.status === "attention" && item.requiresWebview && (
                            <button
                              type="button"
                              onClick={onGoToCompanies}
                              className="ml-2 font-semibold text-[#0B6BCB] hover:underline whitespace-nowrap"
                            >
                              Mở Phiên 3 lớp
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      {/* 3. Bảng dữ liệu hóa đơn 3 cấp rủi ro hỗ trợ Virtual Scroll 5.000+ dòng */}
      <section
        aria-label="Danh sách hóa đơn và cảnh báo rủi ro"
        className="flex min-h-[420px] flex-1 flex-col overflow-hidden rounded-xl border border-[#E2E8F0] bg-white shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      >
        {/* Thanh tỷ lệ phân bổ rủi ro 3 màu mảnh gọn ngay mép trên bảng */}
        {kpis.totalCount > 0 && (
          <div className="flex h-1.5 w-full overflow-hidden bg-[#F1F5F9]" aria-hidden="true">
            <div className="bg-[#16A34A]" style={{ width: `${greenPct}%` }} />
            <div className="bg-[#D97706]" style={{ width: `${yellowPct}%` }} />
            <div className="bg-[#DC2626]" style={{ width: `${redPct}%` }} />
          </div>
        )}

        {/* Thanh lọc 3 màu + tìm kiếm tức thì */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E2E8F0] px-5 py-3">
          <div className="flex items-center gap-1 rounded-lg bg-[#F1F5F9] p-1" role="tablist" aria-label="Lọc theo cấp độ rủi ro">
            {(
              [
                ["all", `Tất cả (${formatVnd(kpis.totalCount)})`],
                ["red", `Kiểm tra ngay (${formatVnd(kpis.redCount)})`],
                ["yellow", `Lưu ý (${formatVnd(kpis.yellowCount)})`],
                ["green", `Hợp lệ (${formatVnd(kpis.greenCount)})`],
              ] as Array<["all" | RiskLevel, string]>
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                aria-selected={riskFilter === key}
                onClick={() => setRiskFilter(key)}
                className={`rounded-md px-3 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap tabular-nums ${
                  riskFilter === key
                    ? "bg-white text-[#0F172A] shadow-xs"
                    : "text-[#475569] hover:text-[#0F172A]"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="relative w-full max-w-sm">
            <Search className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-[#94A3B8]" />
            <label htmlFor="invoice-search" className="sr-only">
              Tìm hóa đơn theo số, ký hiệu, MST hoặc tên đối tác
            </label>
            <input
              id="invoice-search"
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Tìm số HĐ, ký hiệu, MST, tên NCC hoặc lý do rủi ro..."
              className="h-9 w-full rounded-lg border border-[#CBD5E1] bg-white pr-3 pl-9 text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none focus:ring-2 focus:ring-[#0B6BCB]/15"
            />
          </div>
        </div>

        {/* Tiêu đề cột cố định — vừa khít 100% khung desktop 1280px–1440px không tràn ngang */}
        <div className="grid grid-cols-[124px_86px_102px_96px_minmax(150px,1fr)_96px_84px_104px_44px_104px] items-center gap-x-2 border-b border-[#E2E8F0] bg-[#F8FAFC] px-4 py-2.5 text-[11.5px] font-semibold text-[#475569]">
          <span>Ký hiệu / Số</span>
          <span>Ngày lập</span>
          <span>Trạng thái</span>
          <span>MST đối tác</span>
          <span>Tên người bán / mua</span>
          <span className="text-right">Tiền hàng</span>
          <span className="text-right">Tiền thuế</span>
          <span className="text-right">Tổng thanh toán</span>
          <span className="text-center">TK</span>
          <span className="text-right">Kiểm tra rủi ro</span>
        </div>

        {/* Thân bảng Virtual Scroll 60fps */}
        {loadingInvoices ? (
          <div className="space-y-2 p-4" aria-busy="true">
            {Array.from({ length: 8 }).map((_, idx) => (
              <div key={idx} className="h-9 animate-pulse rounded bg-[#F1F5F9]" />
            ))}
          </div>
        ) : filteredRows.length === 0 ? (
          <div className="flex flex-1 flex-col items-center justify-center p-10 text-center">
            <p className="text-sm font-semibold text-[#0F172A]">Không có hóa đơn phù hợp bộ lọc</p>
            <p className="mt-1 text-xs text-[#64748B]">
              Hãy đổi bộ lọc cấp độ rủi ro, xóa từ khóa tìm kiếm hoặc bấm Tải hóa đơn để kéo dữ liệu mới.
            </p>
            {(riskFilter !== "all" || searchQuery || adjOnly) && (
              <button
                type="button"
                onClick={() => {
                  setRiskFilter("all");
                  setSearchQuery("");
                  setAdjOnly(false);
                }}
                className="mt-4 h-9 rounded-lg border border-[#CBD5E1] bg-white px-4 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC]"
              >
                Đặt lại bộ lọc
              </button>
            )}
          </div>
        ) : (
          <div ref={parentRef} className="flex-1 overflow-auto" data-testid="virtual-invoice-list">
            <div style={{ height: `${rowVirtualizer.getTotalSize()}px`, position: "relative" }}>
              {rowVirtualizer.getVirtualItems().map((vRow) => {
                const inv = filteredRows[vRow.index];
                const isSelected = selectedInvoice?.id === inv.id;
                const rowBg =
                  inv.riskLevel === "red"
                    ? "bg-[#FEF2F2]/75 hover:bg-[#FEE2E2]/80"
                    : inv.riskLevel === "yellow"
                      ? "bg-[#FFFBEB]/75 hover:bg-[#FEF3C7]/75"
                      : vRow.index % 2 === 1
                        ? "bg-[#FAFBFD] hover:bg-[#F1F5F9]/80"
                        : "bg-white hover:bg-[#F1F5F9]/80";
                return (
                  <button
                    key={inv.id}
                    type="button"
                    onClick={() => setSelectedInvoice(inv)}
                    style={{
                      position: "absolute",
                      top: 0,
                      left: 0,
                      width: "100%",
                      height: `${vRow.size}px`,
                      transform: `translateY(${vRow.start}px)`,
                    }}
                    className={`grid grid-cols-[124px_86px_102px_96px_minmax(150px,1fr)_96px_84px_104px_44px_104px] items-center gap-x-2 border-b border-[#F1F5F9] px-4 text-left text-xs transition-colors ${rowBg} ${
                      isSelected ? "ring-1 ring-inset ring-[#0B6BCB]" : ""
                    }`}
                  >
                    <span className="truncate font-mono font-semibold text-[#0F172A] tabular-nums">
                      {inv.khhdon}/{inv.shdon}
                    </span>
                    <span className="font-mono text-[#475569] tabular-nums">
                      {formatDateVn(inv.tdlap)}
                    </span>
                    <span className="truncate text-[#334155]">{getInvoiceStatusText(inv.tthai)}</span>
                    <span className="truncate font-mono text-[#334155] tabular-nums">{inv.partnerMst}</span>
                    <span className="truncate pr-2 font-medium text-[#0F172A]" title={inv.partnerName}>
                      {inv.partnerName}
                    </span>
                    <span className="text-right font-mono text-[#334155] tabular-nums">
                      {formatVnd(inv.tgtcthue)}
                    </span>
                    <span className="text-right font-mono text-[#475569] tabular-nums">
                      {formatVnd(inv.tgtthue)}
                    </span>
                    <span className="text-right font-mono font-semibold text-[#0F172A] tabular-nums">
                      {formatVnd(inv.tgtttbso)}
                    </span>
                    <span className="text-center font-mono font-medium text-[#475569] tabular-nums">
                      {inv.accountCode}
                    </span>
                    <span
                      className={`text-right font-semibold ${
                        inv.riskLevel === "red"
                          ? "text-[#DC2626]"
                          : inv.riskLevel === "yellow"
                            ? "text-[#D97706]"
                            : "text-[#16A34A]"
                      }`}
                    >
                      {getRiskLabel(inv.riskLevel)}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Thanh chân bảng hiển thị tổng số dòng & tổng tiền đang lọc */}
        <div className="flex items-center justify-between border-t border-[#E2E8F0] bg-[#F8FAFC] px-5 py-2.5 text-xs text-[#64748B] tabular-nums">
          <span>
            Đang hiển thị <strong className="font-mono text-[#0F172A]">{formatVnd(filteredRows.length)}</strong> /{" "}
            <strong className="font-mono text-[#0F172A]">{formatVnd(invoices.length)}</strong> hóa đơn
          </span>
          <span>Bấm vào bất kỳ dòng nào để soi chi tiết đối chiếu JSON &amp; XML gốc</span>
        </div>
      </section>

      {/* Ngăn trượt chi tiết đối chiếu hóa đơn */}
      {selectedInvoice && (
        <div className="fixed inset-0 z-30 flex justify-end bg-[#0F172A]/25">
          <div
            role="dialog"
            aria-label="Chi tiết đối chiếu hóa đơn"
            className="flex h-full w-full max-w-md flex-col border-l border-[#E2E8F0] bg-white shadow-2xl"
          >
            <div className="flex items-center justify-between border-b border-[#E2E8F0] bg-[#0B1220] px-5 py-4 text-white">
              <div>
                <div className="flex items-center gap-2 font-mono text-sm font-bold">
                  <span>
                    {selectedInvoice.khhdon} · Số {selectedInvoice.shdon}
                  </span>
                  <button
                    type="button"
                    aria-label="Sao chép ký hiệu và số hóa đơn"
                    onClick={() => copyValue("inv", `${selectedInvoice.khhdon}/${selectedInvoice.shdon}`)}
                    className="rounded p-1 text-[#94A3B8] hover:bg-white/10 hover:text-white"
                  >
                    {copiedField === "inv" ? <Check className="h-3.5 w-3.5 text-[#4ADE80]" /> : <Copy className="h-3.5 w-3.5" />}
                  </button>
                </div>
                <div className="mt-0.5 text-xs text-[#94A3B8]">
                  Ngày lập {formatDateVn(selectedInvoice.tdlap)} · {getInvoiceStatusText(selectedInvoice.tthai)}
                </div>
              </div>
              <button
                type="button"
                aria-label="Đóng chi tiết hóa đơn"
                onClick={() => setSelectedInvoice(null)}
                className="rounded-lg p-1.5 text-[#94A3B8] hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 space-y-5 overflow-y-auto p-5 text-sm">
              <div>
                <div className="text-xs font-medium text-[#64748B]">Đối tác giao dịch</div>
                <div className="mt-1 font-semibold text-[#0F172A]">{selectedInvoice.partnerName}</div>
                <div className="mt-1 flex items-center gap-2 font-mono text-xs text-[#475569]">
                  <span>MST: {selectedInvoice.partnerMst}</span>
                  <button
                    type="button"
                    onClick={() => copyValue("mst", selectedInvoice.partnerMst)}
                    className="inline-flex items-center gap-1 text-[11px] font-medium text-[#0B6BCB] hover:underline"
                  >
                    {copiedField === "mst" ? "Đã chép" : "Sao chép"}
                  </button>
                </div>
              </div>

              <dl className="space-y-2.5 border-y border-[#E2E8F0] py-4 text-xs">
                <div className="flex justify-between">
                  <dt className="text-[#64748B]">Tiền hàng chưa thuế</dt>
                  <dd className="font-mono font-medium tabular-nums">{formatVnd(selectedInvoice.tgtcthue)} đ</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-[#64748B]">Tiền thuế GTGT</dt>
                  <dd className="font-mono font-medium tabular-nums">{formatVnd(selectedInvoice.tgtthue)} đ</dd>
                </div>
                <div className="flex justify-between text-sm font-bold text-[#0F172A]">
                  <dt>Tổng cộng thanh toán</dt>
                  <dd className="font-mono tabular-nums">{formatVnd(selectedInvoice.tgtttbso)} đ</dd>
                </div>
                <div className="flex justify-between pt-1">
                  <dt className="text-[#64748B]">Định khoản gợi ý (TT200 / TT133)</dt>
                  <dd className="font-mono font-semibold text-[#0B6BCB]">
                    Có TK {selectedInvoice.accountCode}
                  </dd>
                </div>
              </dl>

              <div>
                <div className="text-xs font-semibold text-[#0F172A]">
                  Kết quả kiểm tra rủi ro:{" "}
                  <span
                    className={
                      selectedInvoice.riskLevel === "red"
                        ? "text-[#DC2626]"
                        : selectedInvoice.riskLevel === "yellow"
                          ? "text-[#D97706]"
                          : "text-[#16A34A]"
                    }
                  >
                    {getRiskLabel(selectedInvoice.riskLevel)}
                  </span>
                </div>
                {selectedInvoice.riskReasons.length === 0 ? (
                  <p className="mt-2 text-xs leading-relaxed text-[#475569]">
                    Khớp 100% giữa dữ liệu JSON cổng Thuế và tệp XML gốc; đối tác không nằm trong danh sách rủi ro BHP.
                  </p>
                ) : (
                  <ul className="mt-2 list-disc space-y-1.5 pl-4 text-xs leading-relaxed text-[#334155]">
                    {selectedInvoice.riskReasons.map((reason, i) => (
                      <li key={i}>{reason}</li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
