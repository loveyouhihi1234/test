import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CheckCircle2, Download, FileCheck2, FileWarning, FolderOpen, Square } from "lucide-react";
import { desktopBridge } from "../bridge/desktopBridge";
import type {
  BatchProgressItem,
  CompanyRecord,
  HosoBatchOptions,
  HosoKind,
  HosoRow,
  HosoRowKindStatus,
  HosoSource,
  HosoToKhaiOption,
} from "../types";
import {
  formatDateVn,
  getHosoDatePresets,
  HOSO_DECLARATION_TYPES,
  validateHosoDateRange,
} from "../utils/accounting";

interface HosoViewProps {
  activeCompany: CompanyRecord | undefined;
  selectedMsts: string[];
  outputRootDir: string;
  syncTriggerSignal: number;
  isBatchRunning: boolean;
  batchProgress: { percent: number; message: string };
  batchSummary: BatchProgressItem[];
  liveRowStatuses: Record<string, Partial<Record<HosoKind, HosoRowKindStatus>>>;
  onResetLiveRowStatuses: () => void;
  onStartHosoBatch: (options: HosoBatchOptions) => void;
  onStopRun: () => void;
  onGoToCompanies: () => void;
  onOpenOutputDir: (dir: string) => void;
}

const isRejectedRow = (trangThai: string) => /không chấp nhận|từ chối/i.test(trangThai || "");

function batchStatusMeta(status: BatchProgressItem["status"]): { label: string; color: string } {
  switch (status) {
    case "done":
      return { label: "Hoàn tất", color: "text-[#16A34A]" };
    case "running":
      return { label: "Đang xử lý", color: "text-[#0B6BCB]" };
    case "attention":
      return { label: "Cần can thiệp", color: "text-[#D97706]" };
    case "stopped":
      return { label: "Đã dừng", color: "text-[#64748B]" };
    default:
      return { label: "Đang chờ", color: "text-[#64748B]" };
  }
}

export const HosoView: React.FC<HosoViewProps> = ({
  activeCompany,
  selectedMsts,
  outputRootDir,
  syncTriggerSignal,
  isBatchRunning,
  batchProgress,
  batchSummary,
  liveRowStatuses,
  onResetLiveRowStatuses,
  onStartHosoBatch,
  onStopRun,
  onGoToCompanies,
  onOpenOutputDir,
}) => {
  const [source, setSource] = useState<HosoSource>("dvc");
  const presets = useMemo(() => getHosoDatePresets(source), [source]);

  const [fromDate, setFromDate] = useState(() => {
    const list = getHosoDatePresets("dvc");
    return list[list.length - 1]?.fromDate || "2025-07-01";
  });
  const [toDate, setToDate] = useState(() => {
    const list = getHosoDatePresets("dvc");
    return list[list.length - 1]?.toDate || "2025-12-31";
  });
  const [activePreset, setActivePreset] = useState<string | null>("thisYear");

  const [declSearch, setDeclSearch] = useState("");
  const [declCode, setDeclCode] = useState("ALL");
  const [portalToKhaiOptions, setPortalToKhaiOptions] = useState<HosoToKhaiOption[]>([]);

  const [dlHoso, setDlHoso] = useState(true);
  const [dlThongBao, setDlThongBao] = useState(true);
  const [acceptedOnly, setAcceptedOnly] = useState(true);

  const [rows, setRows] = useState<HosoRow[]>([]);
  const [localRowStatuses, setLocalRowStatuses] = useState<
    Record<string, Partial<Record<HosoKind, HosoRowKindStatus>>>
  >({});
  const [isSearching, setIsSearching] = useState(false);
  const [isDownloading, setIsDownloading] = useState(false);
  const [dateError, setDateError] = useState("");
  const [actionMsg, setActionMsg] = useState("");
  const [actionIsError, setActionIsError] = useState(false);
  const [lastOutputDir, setLastOutputDir] = useState("");

  const lastSignalRef = useRef<number>(syncTriggerSignal);

  const busy = isBatchRunning || isSearching || isDownloading;
  const activeMst = activeCompany?.mst || "";

  // Nạp danh sách hồ sơ đã cache từ SQLite mỗi khi đổi công ty hoặc nguồn
  useEffect(() => {
    let cancelled = false;
    if (!activeMst) {
      setRows([]);
      return;
    }
    desktopBridge
      .listCachedHoso(activeMst, source)
      .then((cached) => {
        if (!cancelled) {
          setRows(cached);
          setLocalRowStatuses({});
          setLastOutputDir("");
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeMst, source]);

  // Hợp nhất trạng thái từng dòng từ PyWebView real-time events và kết quả trả về cục bộ
  const mergedRowStatuses = useMemo(() => {
    const out: Record<string, Partial<Record<HosoKind, HosoRowKindStatus>>> = {};
    for (const [id, map] of Object.entries(localRowStatuses)) {
      out[id] = { ...map };
    }
    for (const [id, map] of Object.entries(liveRowStatuses)) {
      out[id] = { ...(out[id] || {}), ...map };
    }
    return out;
  }, [localRowStatuses, liveRowStatuses]);

  const handleSourceChange = (next: HosoSource) => {
    setSource(next);
    const nextPresets = getHosoDatePresets(next);
    const defaultItem =
      nextPresets.find((p) => p.key === (next === "dvc" ? "thisYear" : "h1")) || nextPresets[0];
    if (defaultItem) {
      setFromDate(defaultItem.fromDate);
      setToDate(defaultItem.toDate);
      setActivePreset(defaultItem.key);
    }
    setDateError("");
    setActionMsg("");
    setActionIsError(false);
    setLastOutputDir("");
  };

  const applyPreset = (key: string) => {
    const found = presets.find((p) => p.key === key);
    if (!found) return;
    setFromDate(found.fromDate);
    setToDate(found.toDate);
    setActivePreset(found.key);
    setDateError("");
  };

  const allDeclOptions = useMemo(() => {
    if (portalToKhaiOptions.length > 0) {
      const cleaned = portalToKhaiOptions.filter((o) => o.value);
      return [
        { code: "ALL", label: "Tất cả loại tờ khai" },
        ...cleaned.map((o) => ({ code: o.value, label: o.label || o.value })),
      ];
    }
    return HOSO_DECLARATION_TYPES;
  }, [portalToKhaiOptions]);

  const filteredDeclOptions = useMemo(() => {
    const q = declSearch.trim().toLowerCase();
    if (!q) return allDeclOptions;
    return allDeclOptions.filter(
      (opt) => opt.code.toLowerCase().includes(q) || opt.label.toLowerCase().includes(q),
    );
  }, [allDeclOptions, declSearch]);

  const selectedKinds = useMemo<HosoKind[]>(() => {
    const list: HosoKind[] = [];
    if (dlHoso) list.push("hoso");
    if (dlThongBao) list.push("thongbao");
    return list;
  }, [dlHoso, dlThongBao]);

  // Cột tải hiển thị theo lựa chọn loại file (bỏ chọn hết thì hiện cả 2 cột giống panel-hoso.js)
  const showHosoCol = dlHoso || (!dlHoso && !dlThongBao);
  const showThongBaoCol = dlThongBao || (!dlHoso && !dlThongBao);

  const acceptedCount = useMemo(
    () => rows.filter((r) => !isRejectedRow(r.trangThai)).length,
    [rows],
  );
  const rejectedCount = rows.length - acceptedCount;

  const visibleRows = useMemo(() => {
    return rows.filter((row) => {
      if (declCode !== "ALL") {
        const matchCode =
          row.maToKhai === declCode ||
          row.tenToKhai.toLowerCase().includes(declCode.toLowerCase());
        if (!matchCode) return false;
      }
      if (acceptedOnly && isRejectedRow(row.trangThai)) return false;
      return true;
    });
  }, [rows, declCode, acceptedOnly]);

  const handleSearchOrBatch = useCallback(async () => {
    const check = validateHosoDateRange(source, fromDate, toDate);
    if (!check.ok) {
      setDateError(check.error);
      setActionMsg("");
      return;
    }
    setDateError("");
    setActionIsError(false);

    // Chế độ Multi-MST: nếu đã tích chọn ≥ 2 công ty trong Kho công ty thì chạy hàng đợi xoay vòng
    if (selectedMsts.length > 1) {
      if (selectedKinds.length === 0) {
        setActionIsError(true);
        setActionMsg("Hãy chọn ít nhất 1 loại tệp cần tải (Hồ sơ khai thuế hoặc Thông báo).");
        return;
      }
      onResetLiveRowStatuses();
      setActionMsg("");
      onStartHosoBatch({
        selectedMsts,
        source,
        fromDate,
        toDate,
        maToKhai: declCode,
        kinds: selectedKinds,
        acceptedOnly,
      });
      return;
    }

    if (!activeMst) {
      setActionIsError(true);
      setActionMsg("Chưa chọn công ty (MST) để tra cứu hồ sơ thuế.");
      return;
    }

    setIsSearching(true);
    setActionMsg(`Đang tra cứu hồ sơ ${source === "dvc" ? "DVC" : "Thuế điện tử"} cho MST ${activeMst}...`);
    onResetLiveRowStatuses();
    setLocalRowStatuses({});
    try {
      const res = await desktopBridge.searchHoso(activeMst, {
        source,
        fromDate,
        toDate,
        maToKhai: declCode === "ALL" ? "" : declCode,
      });
      if (!res.ok) {
        setActionIsError(true);
        setActionMsg(res.message || "Không tra cứu được hồ sơ thuế.");
        return;
      }
      setRows(res.rows || []);
      if (res.toKhai && res.toKhai.length > 0) {
        setPortalToKhaiOptions(res.toKhai);
      }
      setActionIsError(false);
      setActionMsg(res.message);
    } finally {
      setIsSearching(false);
    }
  }, [
    source,
    fromDate,
    toDate,
    selectedMsts,
    selectedKinds,
    declCode,
    acceptedOnly,
    activeMst,
    onResetLiveRowStatuses,
    onStartHosoBatch,
  ]);

  // Nối nút hành động chính trên TopBar ("Đồng bộ DVC" / "Chạy lô N công ty") vào luồng thật
  useEffect(() => {
    if (syncTriggerSignal !== lastSignalRef.current) {
      lastSignalRef.current = syncTriggerSignal;
      void handleSearchOrBatch();
    }
  }, [syncTriggerSignal, handleSearchOrBatch]);

  const executeDownload = async (ids: string[], kinds: HosoKind[]) => {
    if (!activeMst) return;
    if (kinds.length === 0) {
      setActionIsError(true);
      setActionMsg("Hãy chọn ít nhất 1 loại tệp cần tải (Hồ sơ khai thuế hoặc Thông báo).");
      return;
    }
    if (ids.length === 0) {
      setActionIsError(true);
      setActionMsg("Không có hồ sơ nào phù hợp ở trạng thái đang chọn.");
      return;
    }

    setDateError("");
    setActionIsError(false);
    setIsDownloading(true);

    // Đánh dấu trạng thái đang tải cho đúng các ô đang chạy
    setLocalRowStatuses((prev) => {
      const next = { ...prev };
      for (const id of ids) {
        const entry = { ...(next[id] || {}) };
        for (const k of kinds) {
          entry[k] = { state: "loading", text: "Đang tải…" };
        }
        next[id] = entry;
      }
      return next;
    });

    try {
      const res = await desktopBridge.downloadHosoRows(activeMst, {
        source,
        ids,
        kinds,
        acceptedOnly,
        fromDate,
        toDate,
        maToKhai: declCode === "ALL" ? "" : declCode,
        rows,
      });
      if (res.rowResults) {
        setLocalRowStatuses((prev) => {
          const next = { ...prev };
          for (const rr of res.rowResults || []) {
            next[rr.id] = { ...(next[rr.id] || {}), ...rr.kinds };
          }
          return next;
        });
      }
      if (!res.ok) {
        setActionIsError(true);
        setActionMsg(res.message || "Tải hồ sơ thuế không thành công.");
        return;
      }
      if (res.outputDir) {
        setLastOutputDir(res.outputDir);
      }
      setActionIsError(false);
      setActionMsg(res.message);
    } finally {
      setIsDownloading(false);
    }
  };

  const handleDownloadAll = () => {
    const ids = visibleRows.map((r) => r.id);
    void executeDownload(ids, selectedKinds);
  };

  const handleDownloadCell = (row: HosoRow, kind: HosoKind) => {
    void executeDownload([row.id], [kind]);
  };

  const folderLabel = source === "dvc" ? "DVC" : "ThueDienTu";
  const previewPath = `${outputRootDir ? "HoSoThue" : "HoSoThue"}/${activeCompany?.name || activeMst || "CongTy"}/${folderLabel}`;

  const renderStatusText = (st: HosoRowKindStatus | undefined) => {
    if (!st || st.state === "idle") return null;
    if (st.state === "loading") {
      return <span className="text-[11px] font-medium text-[#0B6BCB]">Đang tải…</span>;
    }
    if (st.state === "ok") {
      return <span className="text-[11px] font-semibold text-[#16A34A]">✓ {st.text}</span>;
    }
    if (st.state === "warn") {
      return (
        <span className="text-[11px] font-medium text-[#D97706]" title={st.text}>
          {st.text}
        </span>
      );
    }
    return (
      <span className="max-w-[160px] truncate text-[11px] font-medium text-[#DC2626]" title={st.text}>
        {st.text}
      </span>
    );
  };

  return (
    <div className="mx-auto flex h-full w-full max-w-[1440px] flex-col gap-5 p-6">
      {/* 1. Dải 3 chỉ số tổng quan hồ sơ thuế */}
      <section aria-label="Tổng quan hồ sơ thuế" className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Tổng hồ sơ tra cứu</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
              <FileCheck2 className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#0F172A] tabular-nums">
            {rows.length}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">
            Nguồn {source === "dvc" ? "Dịch vụ công (≥ 01/07/2025)" : "Thuế điện tử (< 01/07/2025)"}
          </div>
        </div>

        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Được chấp nhận</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#F0FDF4] text-[#16A34A]">
              <CheckCircle2 className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#16A34A] tabular-nums">
            {acceptedCount}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">Đủ điều kiện tải Tờ khai XML &amp; Thông báo thuế</div>
        </div>

        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Không chấp nhận / Từ chối</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FEF2F2] text-[#DC2626]">
              <FileWarning className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#DC2626] tabular-nums">
            {rejectedCount}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">Tự ẩn khi bật bộ lọc &ldquo;Được chấp nhận&rdquo;</div>
        </div>
      </section>

      {/* 2. Bộ lọc tra cứu mốc 01/07/2025, chọn nhanh kỳ và tùy chọn tệp tải */}
      <section
        aria-label="Bộ lọc tra cứu hồ sơ thuế"
        className="rounded-xl border border-[#E2E8F0] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      >
        <div className="flex flex-col gap-3 border-b border-[#F1F5F9] pb-4">
          {/* Hàng 1: Nguồn + Khoảng ngày + Multi-MST + Nút Tra cứu / Dừng ngay */}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-lg bg-[#F1F5F9] p-1" role="group" aria-label="Nguồn hồ sơ thuế">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleSourceChange("dvc")}
                  className={`rounded-md px-3 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap disabled:opacity-60 ${
                    source === "dvc" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  DVC (≥ 01/07/2025)
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => handleSourceChange("tdt")}
                  className={`rounded-md px-3 py-1.5 text-xs font-semibold transition-colors whitespace-nowrap disabled:opacity-60 ${
                    source === "tdt" ? "bg-white text-[#0F172A] shadow-xs" : "text-[#475569] hover:text-[#0F172A]"
                  }`}
                >
                  Thuế điện tử (&lt; 01/07/2025)
                </button>
              </div>

              <div className="flex items-center gap-1.5">
                <label htmlFor="hoso-from" className="sr-only">
                  Từ ngày nộp
                </label>
                <input
                  id="hoso-from"
                  type="date"
                  value={fromDate}
                  onChange={(e) => {
                    setFromDate(e.target.value);
                    setActivePreset(null);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] px-2 font-mono text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
                />
                <span className="text-xs text-[#64748B]">đến</span>
                <label htmlFor="hoso-to" className="sr-only">
                  Đến ngày nộp
                </label>
                <input
                  id="hoso-to"
                  type="date"
                  value={toDate}
                  onChange={(e) => {
                    setToDate(e.target.value);
                    setActivePreset(null);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] px-2 font-mono text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
                />
              </div>
            </div>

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

              {busy ? (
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
                  onClick={() => void handleSearchOrBatch()}
                  disabled={!activeMst && selectedMsts.length === 0}
                  className="inline-flex h-9 items-center rounded-lg border border-[#0B6BCB] bg-[#EFF6FF] px-3.5 text-xs font-semibold text-[#0B6BCB] transition-colors hover:bg-[#DBEAFE] disabled:opacity-50 whitespace-nowrap"
                >
                  {selectedMsts.length > 1 ? `Chạy lô ${selectedMsts.length} công ty` : "Tra cứu hồ sơ"}
                </button>
              )}
            </div>
          </div>

          {/* Hàng 2: Chọn nhanh kỳ theo nguồn (khớp panel-hoso.js) + Lọc trạng thái */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-1 text-[11.5px] font-medium text-[#64748B]">Chọn nhanh kỳ:</span>
              {presets.map((p) => {
                const isActive = activePreset === p.key;
                return (
                  <button
                    key={p.key}
                    type="button"
                    onClick={() => applyPreset(p.key)}
                    title={`${formatDateVn(p.fromDate)} – ${formatDateVn(p.toDate)}`}
                    className={`h-7 rounded-md border px-2.5 text-xs font-medium transition-colors whitespace-nowrap ${
                      isActive
                        ? "border-[#0B6BCB] bg-[#EFF6FF] font-semibold text-[#0B6BCB]"
                        : "border-[#E2E8F0] bg-[#F8FAFC] text-[#475569] hover:border-[#CBD5E1] hover:bg-white hover:text-[#0F172A]"
                    }`}
                  >
                    {p.label}
                  </button>
                );
              })}
              <span className="ml-1 text-[11px] text-[#94A3B8]">Tối đa 12 tháng/lần</span>
            </div>

            <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-[#475569]">
              <input
                type="checkbox"
                checked={acceptedOnly}
                onChange={(e) => setAcceptedOnly(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>Chỉ lấy &ldquo;Được chấp nhận&rdquo;</span>
            </label>
          </div>
        </div>

        {/* Hàng 3: Combobox gõ tìm nhanh loại tờ khai + Chọn tệp tải */}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-4">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <label htmlFor="decl-filter-input" className="text-xs font-semibold text-[#334155] whitespace-nowrap">
              Loại tờ khai:
            </label>
            <input
              id="decl-filter-input"
              type="text"
              value={declSearch}
              onChange={(e) => setDeclSearch(e.target.value)}
              placeholder="Gõ 01/GTGT, TNCN, BCTC..."
              className="h-9 w-48 rounded-lg border border-[#CBD5E1] px-3 text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
            />
            <select
              aria-label="Chọn loại tờ khai"
              value={declCode}
              onChange={(e) => setDeclCode(e.target.value)}
              className="h-9 min-w-[260px] flex-1 rounded-lg border border-[#CBD5E1] bg-white px-3 text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none"
            >
              {filteredDeclOptions.map((opt) => (
                <option key={opt.code} value={opt.code}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex flex-wrap items-center gap-4 text-xs text-[#334155]">
            <span className="font-semibold text-[#475569]">Tệp cần tải:</span>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium whitespace-nowrap">
              <input
                type="checkbox"
                checked={dlHoso}
                onChange={(e) => setDlHoso(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>Hồ sơ khai thuế</span>
            </label>
            <label className="inline-flex cursor-pointer items-center gap-2 font-medium whitespace-nowrap">
              <input
                type="checkbox"
                checked={dlThongBao}
                onChange={(e) => setDlThongBao(e.target.checked)}
                className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
              />
              <span>Thông báo thuế</span>
            </label>
          </div>
        </div>

        {dateError && (
          <div role="alert" className="mt-3 text-xs font-semibold text-[#DC2626]">
            {dateError}
          </div>
        )}
        {actionMsg && !dateError && (
          <div
            className={`mt-3 text-xs font-medium ${actionIsError ? "text-[#DC2626]" : "text-[#15803D]"}`}
          >
            {actionMsg}
          </div>
        )}

        {/* Thanh tiến độ & bảng trạng thái Multi-MST khi chạy lô Hồ sơ thuế */}
        {(isBatchRunning || batchSummary.length > 0) && (
          <div className="mt-4 border-t border-[#F1F5F9] pt-4">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-[#0F172A]">
                {batchProgress.message || "Đang xử lý hàng đợi Hồ sơ thuế..."}
              </span>
              <span className="font-mono font-semibold text-[#0B6BCB] tabular-nums">
                {batchProgress.percent}%
              </span>
            </div>
            <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-[#E2E8F0]">
              <div
                className="h-full rounded-full bg-[#0B6BCB] transition-all duration-300"
                style={{ width: `${Math.min(100, Math.max(0, batchProgress.percent))}%` }}
              />
            </div>

            {batchSummary.length > 0 && (
              <div className="mt-3 overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#E2E8F0] text-[#64748B]">
                    <tr>
                      <th className="py-1.5 pr-3 font-medium">MST</th>
                      <th className="py-1.5 pr-3 font-medium">Công ty</th>
                      <th className="py-1.5 pr-3 font-medium">Trạng thái</th>
                      <th className="py-1.5 pr-3 text-right font-medium">Tệp đã lưu</th>
                      <th className="py-1.5 font-medium">Ghi chú</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#F1F5F9]">
                    {batchSummary.map((item) => {
                      const meta = batchStatusMeta(item.status);
                      return (
                        <tr key={item.mst}>
                          <td className="py-1.5 pr-3 font-mono font-medium text-[#0F172A] tabular-nums whitespace-nowrap">
                            {item.mst}
                          </td>
                          <td className="py-1.5 pr-3 text-[#334155]">{item.name}</td>
                          <td className={`py-1.5 pr-3 font-semibold whitespace-nowrap ${meta.color}`}>
                            {meta.label}
                          </td>
                          <td className="py-1.5 pr-3 text-right font-mono tabular-nums text-[#0F172A]">
                            {item.downloadedCount}
                          </td>
                          <td className="py-1.5 text-[#475569]">
                            <div className="flex items-center justify-between gap-3">
                              <span>{item.note}</span>
                              {item.outputDir && item.status === "done" && (
                                <button
                                  type="button"
                                  onClick={() => onOpenOutputDir(item.outputDir!)}
                                  className="inline-flex items-center gap-1 text-xs font-semibold text-[#0B6BCB] hover:underline whitespace-nowrap"
                                >
                                  <FolderOpen className="h-3.5 w-3.5" />
                                  Mở thư mục
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>

      {/* 3. Bảng kết quả hồ sơ thuế — TUYỆT ĐỐI KHÔNG có nút xuất Excel tổng hợp */}
      <section
        aria-label="Danh sách hồ sơ thuế tra cứu được"
        className="flex flex-1 flex-col overflow-hidden rounded-xl border border-[#E2E8F0] bg-white shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#E2E8F0] px-5 py-3">
          <div className="min-w-0 truncate text-xs font-semibold text-[#0F172A]">
            Danh sách tờ khai ({visibleRows.length}/{rows.length}) · Thư mục lưu:{" "}
            <span className="font-mono text-[#0B6BCB]" title={lastOutputDir || previewPath}>
              {previewPath}
            </span>
          </div>

          <div className="flex items-center gap-2">
            {lastOutputDir && (
              <button
                type="button"
                onClick={() => onOpenOutputDir(lastOutputDir)}
                className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#CBD5E1] bg-white px-3 text-xs font-semibold text-[#0B6BCB] hover:bg-[#F8FAFC] whitespace-nowrap"
              >
                <FolderOpen className="h-3.5 w-3.5" />
                Mở thư mục
              </button>
            )}
            <button
              type="button"
              disabled={busy || visibleRows.length === 0 || selectedKinds.length === 0}
              onClick={handleDownloadAll}
              className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-[#0B6BCB] px-3.5 text-xs font-semibold text-white hover:bg-[#0958A8] disabled:opacity-50 whitespace-nowrap"
            >
              <Download className="h-3.5 w-3.5" />
              Tải tất cả hồ sơ ({visibleRows.length})
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-[#E2E8F0] bg-[#F8FAFC] text-[#475569]">
              <tr>
                <th className="px-4 py-2.5 font-semibold">Mã giao dịch</th>
                <th className="px-4 py-2.5 font-semibold">Tờ khai / Hồ sơ</th>
                <th className="px-4 py-2.5 font-semibold">Kỳ kê khai</th>
                <th className="px-4 py-2.5 font-semibold">Ngày nộp</th>
                <th className="px-4 py-2.5 font-semibold">Trạng thái xử lý</th>
                {showHosoCol && <th className="px-4 py-2.5 font-semibold">Hồ sơ khai thuế</th>}
                {showThongBaoCol && <th className="px-4 py-2.5 font-semibold">Thông báo</th>}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F5F9]">
              {visibleRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={5 + (showHosoCol ? 1 : 0) + (showThongBaoCol ? 1 : 0)}
                    className="px-4 py-10 text-center text-[#64748B]"
                  >
                    Không có hồ sơ nào khớp bộ lọc hiện tại. Hãy chọn kỳ nộp rồi bấm &ldquo;Tra cứu hồ sơ&rdquo;.
                  </td>
                </tr>
              ) : (
                visibleRows.map((row) => {
                  const isRejected = isRejectedRow(row.trangThai);
                  const rowSt = mergedRowStatuses[row.id] || {};
                  return (
                    <tr key={row.id} className="hover:bg-[#F8FAFC]">
                      <td className="px-4 py-3 font-mono font-medium text-[#0F172A] tabular-nums whitespace-nowrap">
                        {row.maGiaoDich}
                      </td>
                      <td className="px-4 py-3 font-medium text-[#0F172A]">{row.tenToKhai}</td>
                      <td className="px-4 py-3 text-[#334155] whitespace-nowrap">{row.kyKeKhai}</td>
                      <td className="px-4 py-3 font-mono text-[#475569] tabular-nums whitespace-nowrap">
                        {formatDateVn(row.ngayNop)}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span className={isRejected ? "font-semibold text-[#DC2626]" : "font-semibold text-[#16A34A]"}>
                          {row.trangThai}
                        </span>
                      </td>
                      {showHosoCol && (
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => handleDownloadCell(row, "hoso")}
                              aria-label={`Tải hồ sơ khai thuế ${row.maGiaoDich}`}
                              className="inline-flex h-7 items-center rounded-md border border-[#CBD5E1] bg-white px-2.5 text-[11.5px] font-semibold text-[#0F172A] hover:bg-[#F1F5F9] disabled:opacity-50"
                            >
                              Tải xuống
                            </button>
                            {renderStatusText(rowSt.hoso)}
                          </div>
                        </td>
                      )}
                      {showThongBaoCol && (
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => handleDownloadCell(row, "thongbao")}
                              aria-label={`Tải thông báo ${row.maGiaoDich}`}
                              className="inline-flex h-7 items-center rounded-md border border-[#CBD5E1] bg-white px-2.5 text-[11.5px] font-semibold text-[#0F172A] hover:bg-[#F1F5F9] disabled:opacity-50"
                            >
                              Tải xuống
                            </button>
                            {renderStatusText(rowSt.thongbao)}
                          </div>
                        </td>
                      )}
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
