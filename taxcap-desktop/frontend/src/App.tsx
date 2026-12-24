import React, { useCallback, useEffect, useRef, useState } from "react";
import { desktopBridge } from "./bridge/desktopBridge";
import { CompaniesView } from "./components/CompaniesView";
import { HddtView } from "./components/HddtView";
import { HosoView } from "./components/HosoView";
import { LicenseGate } from "./components/LicenseGate";
import { SettingsView } from "./components/SettingsView";
import { Sidebar } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import type {
  AppSettings,
  AuthPortal,
  BatchProgressItem,
  BootstrapPayload,
  CompanySaveInput,
  HddtRunOptions,
  HosoBatchOptions,
  HosoKind,
  HosoRowKindStatus,
  InvoiceRow,
  NavSection,
  SessionStatusMap,
} from "./types";

function mapPythonBatchItems(rawItems: unknown): BatchProgressItem[] {
  if (!Array.isArray(rawItems)) return [];
  return rawItems.map((entry) => {
    const it = entry as Record<string, unknown>;
    const rawStatus = String(it.status || "queued");
    const status = (
      ["queued", "pending", "running", "done", "attention", "stopped"].includes(rawStatus)
        ? rawStatus
        : "queued"
    ) as BatchProgressItem["status"];
    const extra = (it.extra as Record<string, unknown> | undefined) || {};
    return {
      mst: String(it.mst || ""),
      name: String(it.name || it.mst || ""),
      status,
      layer: Number(it.layer || 0) || undefined,
      requiresWebview: Boolean(it.requiresWebview),
      downloadedCount: Number(it.processedCount || 0),
      redCount: Number(extra.redCount || 0),
      note: String(it.note || ""),
      outputDir: extra.outputDir ? String(extra.outputDir) : undefined,
      sheetCount: Number(extra.sheetCount || 0) || undefined,
      mergedPdfPages: Number(extra.mergedPdfPages || 0) || undefined,
      statusChangedCount: Number(extra.statusChangedCount || 0) || undefined,
    };
  });
}

export const App: React.FC = () => {
  const [boot, setBoot] = useState<BootstrapPayload | null>(null);
  const [activeSection, setActiveSection] = useState<NavSection>("hddt");
  const [activeMst, setActiveMst] = useState<string>("");
  const [selectedMsts, setSelectedMsts] = useState<string[]>([]);
  const [sessionStatuses, setSessionStatuses] = useState<SessionStatusMap>({});
  const [invoices, setInvoices] = useState<InvoiceRow[]>([]);
  const [loadingInvoices, setLoadingInvoices] = useState(false);

  const [isRunning, setIsRunning] = useState(false);
  const [runProgress, setRunProgress] = useState<{ percent: number; message: string; logs: string[] }>({
    percent: 0,
    message: "",
    logs: [],
  });
  const [batchSummary, setBatchSummary] = useState<BatchProgressItem[]>([]);

  // Tiến độ & trạng thái từng dòng cho phân hệ Hồ sơ thuế (Chặng 5)
  const [hosoBatchRunning, setHosoBatchRunning] = useState(false);
  const [hosoBatchProgress, setHosoBatchProgress] = useState<{ percent: number; message: string }>({
    percent: 0,
    message: "",
  });
  const [hosoBatchSummary, setHosoBatchSummary] = useState<BatchProgressItem[]>([]);
  const [hosoRowStatuses, setHosoRowStatuses] = useState<
    Record<string, Partial<Record<HosoKind, HosoRowKindStatus>>>
  >({});

  const stopFlagRef = useRef(false);

  // Tín hiệu kích hoạt từ nút hành động chính trên TopBar tới từng phân hệ (không để nút chết)
  const [hddtRunSignal, setHddtRunSignal] = useState(0);
  const [hosoSyncSignal, setHosoSyncSignal] = useState(0);
  const [companyAddSignal, setCompanyAddSignal] = useState(0);

  const loadBootstrap = useCallback(async () => {
    const data = await desktopBridge.getBootstrapState();
    setBoot(data);
    setSessionStatuses(data.sessionStatuses || {});
    if (data.companies.length > 0) {
      setActiveMst((prev) => prev || data.companies[0].mst);
    }
  }, []);

  useEffect(() => {
    loadBootstrap();
    const onPyWebViewReady = () => {
      loadBootstrap();
    };
    window.addEventListener("pywebviewready", onPyWebViewReady);
    return () => window.removeEventListener("pywebviewready", onPyWebViewReady);
  }, [loadBootstrap]);

  // Nạp danh sách hóa đơn từ SQLite (hoặc dữ liệu 5.000 dòng trên chế độ xem trước trình duyệt)
  useEffect(() => {
    if (!boot?.licenseStatus.evaluation.unlocked || !activeMst) {
      setInvoices([]);
      return;
    }
    let cancelled = false;
    setLoadingInvoices(true);
    desktopBridge
      .listCachedInvoices(activeMst)
      .then((rows) => {
        if (!cancelled) setInvoices(rows);
      })
      .finally(() => {
        if (!cancelled) setLoadingInvoices(false);
      });
    return () => {
      cancelled = true;
    };
  }, [boot?.licenseStatus.evaluation.unlocked, activeMst]);

  // Lắng nghe sự kiện tiến độ & phiên thời gian thực từ luồng nền Python PyWebView
  useEffect(() => {
    const handler = (ev: Event) => {
      const detail = (ev as CustomEvent<{ type: string; payload: Record<string, unknown> }>).detail;
      if (!detail) return;
      const payload = detail.payload || {};

      if (detail.type === "worker_stop_requested") {
        const stopMsg = String(payload.message || "Đang dừng an toàn và bảo toàn dữ liệu đã tải...");
        setRunProgress((prev) => ({ ...prev, message: stopMsg }));
        setHosoBatchProgress((prev) => ({ ...prev, message: stopMsg }));
      } else if (detail.type === "hddt_progress") {
        const msg = String(payload.message || "");
        if (msg) {
          setRunProgress((prev) => ({ ...prev, message: msg }));
        }
      } else if (detail.type === "hoso_progress") {
        const msg = String(payload.message || "");
        const done = Number(payload.done || 0);
        const total = Number(payload.total || 0);
        setHosoBatchProgress((prev) => ({
          percent: total > 0 ? Math.min(99, Math.round((done / total) * 100)) : prev.percent,
          message: msg || prev.message,
        }));
      } else if (detail.type === "hoso_row_status") {
        const rowId = String(payload.id || "");
        const kind = (payload.kind === "thongbao" ? "thongbao" : "hoso") as HosoKind;
        const rawState = String(payload.state || "idle");
        const state = (
          ["idle", "loading", "ok", "warn", "error"].includes(rawState) ? rawState : "idle"
        ) as HosoRowKindStatus["state"];
        const text = String(payload.text || "");
        if (rowId) {
          setHosoRowStatuses((prev) => ({
            ...prev,
            [rowId]: { ...(prev[rowId] || {}), [kind]: { state, text } },
          }));
        }
      } else if (detail.type === "auth_session_updated") {
        desktopBridge.getSessionStatuses().then(setSessionStatuses).catch(() => {});
      } else if (detail.type === "batch_started" || detail.type === "batch_progress") {
        const portal = String(payload.portal || "hddt").toLowerCase();
        const isHosoPortal = portal === "dvc" || portal === "tdt";
        const items = mapPythonBatchItems(payload.items);
        const total = Math.max(1, items.length);
        const finished = items.filter((i) =>
          ["done", "attention", "stopped"].includes(i.status),
        ).length;
        const current = payload.item as Record<string, unknown> | undefined;
        const pct = Math.min(99, Math.round((finished / total) * 100));
        const msg = current
          ? `[${finished}/${total}] ${String(current.mst || "")}: ${String(current.note || "")}`
          : `Đang chạy hàng đợi Multi-MST (${finished}/${total})...`;
        if (isHosoPortal) {
          setHosoBatchSummary(items);
          setHosoBatchRunning(Boolean(payload.running ?? true));
          setHosoBatchProgress({ percent: pct, message: msg });
        } else {
          setBatchSummary(items);
          setIsRunning(Boolean(payload.running ?? true));
          setRunProgress({ percent: pct, message: msg, logs: [] });
        }
      } else if (detail.type === "batch_completed") {
        const portal = String(payload.portal || "hddt").toLowerCase();
        const isHosoPortal = portal === "dvc" || portal === "tdt";
        const items = mapPythonBatchItems(payload.items);
        const doneCount = items.filter((i) => i.status === "done").length;
        const attentionCount = items.filter((i) => i.status === "attention").length;
        const stoppedCount = items.filter((i) => i.status === "stopped").length;
        const doneMsg =
          stoppedCount > 0
            ? `Đã dừng an toàn: ${doneCount} hoàn tất, ${attentionCount} cần can thiệp, ${stoppedCount} đã hủy.`
            : `Hoàn tất lô ${items.length} công ty: ${doneCount} thành công${attentionCount > 0 ? `, ${attentionCount} cần can thiệp` : ""}.`;
        desktopBridge.getSessionStatuses().then(setSessionStatuses).catch(() => {});
        if (isHosoPortal) {
          setHosoBatchSummary(items);
          setHosoBatchRunning(false);
          setHosoBatchProgress({ percent: 100, message: doneMsg });
        } else {
          setBatchSummary(items);
          setIsRunning(false);
          setRunProgress({ percent: 100, message: doneMsg, logs: [] });
          const lastDone = [...items].reverse().find((i) => i.status === "done");
          if (lastDone?.mst) {
            setActiveMst(lastDone.mst);
            desktopBridge
              .listCachedInvoices(lastDone.mst)
              .then((rows) => setInvoices(rows))
              .catch(() => {});
          }
        }
      }
    };
    window.addEventListener("taxcap:event", handler);
    return () => window.removeEventListener("taxcap:event", handler);
  }, []);

  const handleActivate = async (licenseKey: string) => {
    const res = await desktopBridge.activateLicense(licenseKey);
    if (res.ok) {
      await loadBootstrap();
    } else if (boot) {
      setBoot({ ...boot, licenseStatus: res });
    }
    return res;
  };

  const handleRefreshLicense = async () => {
    const res = await desktopBridge.refreshLicense();
    setBoot((prev) => (prev ? { ...prev, licenseStatus: res } : prev));
  };

  const handleDeactivateLicense = async () => {
    const res = await desktopBridge.deactivateLicense();
    setBoot((prev) => (prev ? { ...prev, licenseStatus: res } : prev));
  };

  const handleSaveCompany = async (input: CompanySaveInput) => {
    const res = await desktopBridge.saveCompany(input);
    if (res.ok && res.companies) {
      const nextCompanies = res.companies;
      setBoot((prev) => (prev ? { ...prev, companies: nextCompanies } : prev));
      if (!activeMst && nextCompanies.length > 0) {
        setActiveMst(nextCompanies[0].mst);
      }
    }
    return { ok: res.ok, message: res.message };
  };

  const handleDeleteCompany = async (mst: string) => {
    const res = await desktopBridge.deleteCompany(mst);
    setBoot((prev) => (prev ? { ...prev, companies: res.companies } : prev));
    setSelectedMsts((prev) => prev.filter((item) => item !== mst));
    if (activeMst === mst) {
      setActiveMst(res.companies[0]?.mst || "");
    }
    const updatedSessions = await desktopBridge.getSessionStatuses();
    setSessionStatuses(updatedSessions);
  };

  const handleTestCompanyLogin = async (mst: string, portal: AuthPortal) => {
    const res = await desktopBridge.testCompanyLogin(mst, portal, true);
    if (res.sessionStatuses) {
      setSessionStatuses(res.sessionStatuses);
    }
    return res;
  };

  const handleOpenWebviewLogin = async (mst: string, portal: AuthPortal) => {
    const res = await desktopBridge.openWebviewLogin(mst, portal);
    if (res.sessionStatuses) {
      setSessionStatuses(res.sessionStatuses);
    }
    return res;
  };

  const handleSetManualSession = async (mst: string, hddtJwt: string, dvcCookie: string) => {
    const res = await desktopBridge.setManualSession(mst, hddtJwt, dvcCookie);
    if (res.sessionStatuses) {
      setSessionStatuses(res.sessionStatuses);
    }
    return res;
  };

  const handleClearManualSession = async (mst: string, portal: AuthPortal | "" = "") => {
    const res = await desktopBridge.clearManualSession(mst, portal);
    if (res.sessionStatuses) {
      setSessionStatuses(res.sessionStatuses);
    }
    return res;
  };

  const handleSaveSettings = async (patch: Partial<AppSettings>) => {
    const res = await desktopBridge.saveSettings(patch);
    if (res.ok) {
      setBoot((prev) =>
        prev
          ? {
              ...prev,
              settings: res.settings,
              assets: res.assets || prev.assets,
            }
          : prev,
      );
    }
  };

  const handleStopRun = async () => {
    stopFlagRef.current = true;
    await desktopBridge.requestStop();
    if (!desktopBridge.isDesktopRuntime()) {
      setIsRunning(false);
      setHosoBatchRunning(false);
      setBatchSummary((prev) =>
        prev.map((row) =>
          row.status === "pending" || row.status === "queued" || row.status === "running"
            ? { ...row, status: "stopped", note: "Đã dừng an toàn theo yêu cầu người dùng." }
            : row,
        ),
      );
      setHosoBatchSummary((prev) =>
        prev.map((row) =>
          row.status === "pending" || row.status === "queued" || row.status === "running"
            ? { ...row, status: "stopped", note: "Đã dừng an toàn theo yêu cầu người dùng." }
            : row,
        ),
      );
      setRunProgress((prev) => ({
        ...prev,
        message: "Đã dừng theo yêu cầu người dùng — toàn bộ dữ liệu các MST đã xong được bảo toàn.",
      }));
      setHosoBatchProgress((prev) => ({
        ...prev,
        message: "Đã dừng theo yêu cầu — các tệp hồ sơ thuế đã tải vẫn được lưu an toàn.",
      }));
    }
  };

  const handleStartHddtRun = async (options: HddtRunOptions) => {
    if (!boot || options.selectedMsts.length === 0) return;
    stopFlagRef.current = false;

    // Trên Windows PyWebView thật: đẩy toàn bộ hàng đợi Multi-MST sang luồng nền Python chịu lỗi
    if (desktopBridge.isDesktopRuntime()) {
      setIsRunning(true);
      const kinds = options.kind === "both" ? ["purchase", "sold"] : [options.kind === "sale" ? "sold" : "purchase"];
      const res = await desktopBridge.startMultiMstBatch(options.selectedMsts, "hddt", {
        fromDate: options.fromDate,
        toDate: options.toDate,
        kind: options.kind === "sale" ? "sold" : "purchase",
        kinds,
        form: options.form,
        adjOnly: options.adjOnly,
        exportExcel: options.exportExcel,
        exportXml: options.exportXml,
        exportHtml: options.exportHtml,
        exportPdf: options.exportPdf,
        mergePdf: options.mergePdf,
        pdfScaleMode: options.pdfScaleMode,
        pdfInsertBlankDuplex: options.pdfInsertBlankDuplex,
      });
      if (!res.ok) {
        setIsRunning(false);
        setRunProgress({
          percent: 0,
          message: res.message || "Không thể khởi chạy hàng đợi Multi-MST.",
          logs: [],
        });
      }
      return;
    }

    // Chế độ xem trước trình duyệt: mô phỏng đúng cơ chế xác thực 3 lớp + cô lập lỗi từng công ty
    setIsRunning(true);
    const targets: BatchProgressItem[] = options.selectedMsts.map((mst) => {
      const found = boot.companies.find((c) => c.mst === mst);
      return {
        mst,
        name: found?.name || mst,
        status: "queued",
        downloadedCount: 0,
        redCount: 0,
        note: "Đang chờ tới lượt...",
      };
    });
    setBatchSummary(targets);

    let doneCount = 0;
    let attentionCount = 0;

    for (let idx = 0; idx < targets.length; idx += 1) {
      if (stopFlagRef.current) break;
      const item = targets[idx];
      setBatchSummary((prev) =>
        prev.map((row, i) =>
          i === idx
            ? { ...row, status: "running", note: "Đang xác thực Lớp 1 (API + giải Captcha SVG cục bộ)..." }
            : row,
        ),
      );
      setRunProgress({
        percent: Math.round(((idx + 0.35) / targets.length) * 100),
        message: `[${idx + 1}/${targets.length}] Đang xác thực & đồng bộ ${item.mst} (${options.fromDate} → ${options.toDate})...`,
        logs: [],
      });

      await new Promise((resolve) => window.setTimeout(resolve, 350));
      if (stopFlagRef.current) break;

      const existingRam = sessionStatuses[item.mst]?.hddt?.authenticated;
      const authRes = existingRam
        ? {
            ok: true,
            layer: sessionStatuses[item.mst]?.hddt?.layer || 3,
            requiresWebview: false,
            message: `Dùng phiên RAM Lớp ${sessionStatuses[item.mst]?.hddt?.layer || 3}.`,
          }
        : await handleTestCompanyLogin(item.mst, "hddt");

      if (!authRes.ok) {
        attentionCount += 1;
        setBatchSummary((prev) =>
          prev.map((row, i) =>
            i === idx
              ? {
                  ...row,
                  status: "attention",
                  requiresWebview: Boolean(authRes.requiresWebview ?? true),
                  note: authRes.message,
                }
              : row,
          ),
        );
        continue;
      }

      const loaded = await desktopBridge.listCachedInvoices(
        item.mst,
        options.kind === "both" ? "purchase" : options.kind,
      );
      const redCount = loaded.filter((r) => r.riskLevel === "red").length;
      const comp = boot.companies.find((c) => c.mst === item.mst);
      const sheetCount = options.kind === "both" ? 11 : comp?.entityType === "HKD" ? 9 : 8;
      doneCount += 1;

      setBatchSummary((prev) =>
        prev.map((row, i) =>
          i === idx
            ? {
                ...row,
                status: "done",
                layer: authRes.layer,
                downloadedCount: loaded.length,
                redCount,
                sheetCount: options.exportExcel ? sheetCount : undefined,
                mergedPdfPages: options.exportPdf && options.mergePdf ? loaded.length : undefined,
                outputDir: `${boot.settings.outputDir}\\HoaDon\\${item.mst}\\${options.fromDate}_${options.toDate}`,
                note: [
                  `Xác thực Lớp ${authRes.layer || 1}`,
                  options.exportExcel ? `Excel ${sheetCount} sheet` : null,
                  options.exportPdf ? `PDF Trống đồng (${options.pdfScaleMode === "auto_fit" ? "Auto-Fit" : "53%"})` : null,
                ]
                  .filter(Boolean)
                  .join(" · "),
              }
            : row,
        ),
      );

      if (idx === targets.length - 1) {
        setActiveMst(item.mst);
        setInvoices(loaded);
      }
    }

    if (!stopFlagRef.current) {
      setRunProgress({
        percent: 100,
        message: `Hoàn tất lô ${targets.length} công ty: ${doneCount} thành công${attentionCount > 0 ? `, ${attentionCount} cần can thiệp` : ""}.`,
        logs: [],
      });
    }
    setIsRunning(false);
  };

  const handleStartHosoBatch = async (options: HosoBatchOptions) => {
    if (!boot || options.selectedMsts.length === 0) return;
    stopFlagRef.current = false;

    if (desktopBridge.isDesktopRuntime()) {
      setHosoBatchRunning(true);
      const res = await desktopBridge.startMultiMstBatch(options.selectedMsts, options.source, {
        source: options.source,
        fromDate: options.fromDate,
        toDate: options.toDate,
        maToKhai: options.maToKhai === "ALL" ? "" : options.maToKhai,
        kinds: options.kinds,
        acceptedOnly: options.acceptedOnly,
      });
      if (!res.ok) {
        setHosoBatchRunning(false);
        setHosoBatchProgress({
          percent: 0,
          message: res.message || "Không thể khởi chạy hàng đợi Hồ sơ thuế Multi-MST.",
        });
      }
      return;
    }

    // Chế độ xem trước trình duyệt: mô phỏng đúng quy trình tải Multi-MST cho DVC/TĐT
    setHosoBatchRunning(true);
    const folder = options.source === "dvc" ? "DVC" : "ThueDienTu";
    const targets: BatchProgressItem[] = options.selectedMsts.map((mst) => {
      const found = boot.companies.find((c) => c.mst === mst);
      return {
        mst,
        name: found?.name || mst,
        status: "queued",
        downloadedCount: 0,
        redCount: 0,
        note: "Đang chờ tới lượt...",
      };
    });
    setHosoBatchSummary(targets);

    let doneCount = 0;
    let attentionCount = 0;

    for (let idx = 0; idx < targets.length; idx += 1) {
      if (stopFlagRef.current) break;
      const item = targets[idx];
      setHosoBatchSummary((prev) =>
        prev.map((row, i) =>
          i === idx
            ? { ...row, status: "running", note: `Đang xác thực & tra cứu ${options.source.toUpperCase()}...` }
            : row,
        ),
      );
      setHosoBatchProgress({
        percent: Math.round(((idx + 0.4) / targets.length) * 100),
        message: `[${idx + 1}/${targets.length}] Đang tải Hồ sơ thuế ${folder} cho ${item.mst}...`,
      });

      const existingRam = sessionStatuses[item.mst]?.[options.source]?.authenticated;
      const authRes = existingRam
        ? {
            ok: true,
            layer: sessionStatuses[item.mst]?.[options.source]?.layer || 3,
            requiresWebview: false,
            message: `Dùng phiên RAM Lớp ${sessionStatuses[item.mst]?.[options.source]?.layer || 3}.`,
          }
        : await handleTestCompanyLogin(item.mst, options.source);

      if (stopFlagRef.current) break;
      if (!authRes.ok) {
        attentionCount += 1;
        setHosoBatchSummary((prev) =>
          prev.map((row, i) =>
            i === idx
              ? {
                  ...row,
                  status: "attention",
                  requiresWebview: Boolean(authRes.requiresWebview ?? true),
                  note: authRes.message,
                }
              : row,
          ),
        );
        continue;
      }

      const dl = await desktopBridge.downloadHosoRows(item.mst, {
        source: options.source,
        kinds: options.kinds,
        acceptedOnly: options.acceptedOnly,
        fromDate: options.fromDate,
        toDate: options.toDate,
        maToKhai: options.maToKhai,
      });

      doneCount += 1;
      setHosoBatchSummary((prev) =>
        prev.map((row, i) =>
          i === idx
            ? {
                ...row,
                status: "done",
                layer: authRes.layer,
                downloadedCount: dl.downloadedFiles || 0,
                redCount: dl.errorCount || 0,
                outputDir: dl.outputDir,
                note: `Xác thực Lớp ${authRes.layer || 1} · ${dl.message}`,
              }
            : row,
        ),
      );
    }

    if (!stopFlagRef.current) {
      setHosoBatchProgress({
        percent: 100,
        message: `Hoàn tất lô Hồ sơ thuế ${targets.length} công ty: ${doneCount} thành công${attentionCount > 0 ? `, ${attentionCount} cần can thiệp` : ""}.`,
      });
    }
    setHosoBatchRunning(false);
  };

  if (!boot) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#F3F6FA] text-sm font-medium text-[#475569]">
        Đang khởi tạo TaxCap Desktop...
      </div>
    );
  }

  if (!boot.licenseStatus.evaluation.unlocked) {
    return (
      <LicenseGate
        licenseStatus={boot.licenseStatus}
        runtimeMode={boot.runtimeMode}
        onActivate={handleActivate}
      />
    );
  }

  const activeCompany = boot.companies.find((c) => c.mst === activeMst);

  const primaryActionMap: Record<NavSection, { label: string; handler: () => void; disabled?: boolean }> = {
    hddt: {
      label: isRunning
        ? "Đang tải dữ liệu..."
        : selectedMsts.length > 1
          ? `Chạy lô ${selectedMsts.length} công ty`
          : "Tải hóa đơn",
      disabled: isRunning || (!activeMst && selectedMsts.length === 0),
      handler: () => setHddtRunSignal((n) => n + 1),
    },
    hoso: {
      label: hosoBatchRunning
        ? "Đang tải hồ sơ..."
        : selectedMsts.length > 1
          ? `Chạy lô ${selectedMsts.length} công ty`
          : "Đồng bộ DVC",
      disabled: hosoBatchRunning || (!activeMst && selectedMsts.length === 0),
      handler: () => setHosoSyncSignal((n) => n + 1),
    },
    companies: {
      label: selectedMsts.length > 0 ? `Tải ${selectedMsts.length} công ty` : "Thêm công ty",
      handler: () => {
        if (selectedMsts.length > 0) {
          setActiveSection("hddt");
        } else {
          setCompanyAddSignal((n) => n + 1);
        }
      },
    },
    settings: {
      label: "Đồng bộ bản quyền",
      handler: handleRefreshLicense,
    },
  };

  const currentCta = primaryActionMap[activeSection];

  return (
    <div className="flex h-screen w-full overflow-hidden bg-[#F3F6FA] text-[#0F172A]">
      <Sidebar
        activeSection={activeSection}
        onSelectSection={setActiveSection}
        licenseStatus={boot.licenseStatus}
        companyCount={boot.companies.length}
        runtimeMode={boot.runtimeMode}
      />

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <TopBar
          activeSection={activeSection}
          companies={boot.companies}
          activeMst={activeMst}
          onSelectMst={setActiveMst}
          primaryActionLabel={currentCta.label}
          primaryActionDisabled={currentCta.disabled}
          onPrimaryAction={currentCta.handler}
        />

        <main className="min-h-0 flex-1 overflow-y-auto">
          {activeSection === "hddt" && (
            <HddtView
              companies={boot.companies}
              activeMst={activeMst}
              selectedMsts={selectedMsts}
              invoices={invoices}
              loadingInvoices={loadingInvoices}
              settings={boot.settings}
              isRunning={isRunning}
              runProgress={runProgress}
              batchSummary={batchSummary}
              runTriggerSignal={hddtRunSignal}
              onStartRun={handleStartHddtRun}
              onStopRun={handleStopRun}
              onGoToCompanies={() => setActiveSection("companies")}
              onOpenOutputDir={(dir) => {
                desktopBridge.openFolderInExplorer(dir).catch(() => {});
              }}
            />
          )}

          {activeSection === "hoso" && (
            <HosoView
              activeCompany={activeCompany}
              selectedMsts={selectedMsts}
              outputRootDir={boot.settings.outputDir}
              syncTriggerSignal={hosoSyncSignal}
              isBatchRunning={hosoBatchRunning}
              batchProgress={hosoBatchProgress}
              batchSummary={hosoBatchSummary}
              liveRowStatuses={hosoRowStatuses}
              onResetLiveRowStatuses={() => setHosoRowStatuses({})}
              onStartHosoBatch={handleStartHosoBatch}
              onStopRun={handleStopRun}
              onGoToCompanies={() => setActiveSection("companies")}
              onOpenOutputDir={(dir) => {
                desktopBridge.openFolderInExplorer(dir).catch(() => {});
              }}
            />
          )}

          {activeSection === "companies" && (
            <CompaniesView
              companies={boot.companies}
              selectedMsts={selectedMsts}
              sessionStatuses={sessionStatuses}
              dpapiBackend={boot.dpapiBackend}
              addTriggerSignal={companyAddSignal}
              onToggleSelectMst={(mst) =>
                setSelectedMsts((prev) =>
                  prev.includes(mst) ? prev.filter((x) => x !== mst) : [...prev, mst],
                )
              }
              onToggleSelectAll={() =>
                setSelectedMsts((prev) =>
                  prev.length === boot.companies.length ? [] : boot.companies.map((c) => c.mst),
                )
              }
              onSaveCompany={handleSaveCompany}
              onDeleteCompany={handleDeleteCompany}
              onTestCompanyLogin={handleTestCompanyLogin}
              onOpenWebviewLogin={handleOpenWebviewLogin}
              onSetManualSession={handleSetManualSession}
              onClearManualSession={handleClearManualSession}
              onRunBatchForSelected={() => setActiveSection("hddt")}
            />
          )}

          {activeSection === "settings" && (
            <SettingsView
              licenseStatus={boot.licenseStatus}
              settings={boot.settings}
              assets={boot.assets}
              runtimeMode={boot.runtimeMode}
              onRefreshLicense={handleRefreshLicense}
              onDeactivateLicense={handleDeactivateLicense}
              onSaveSettings={handleSaveSettings}
              onPickOutputDir={async () => {
                const res = await desktopBridge.pickOutputDir();
                if (res.ok && res.settings) {
                  setBoot((prev) => (prev ? { ...prev, settings: res.settings! } : prev));
                }
                return res.ok && res.path ? res.path : null;
              }}
              onPickOnnxModel={async () => {
                const res = await desktopBridge.pickOnnxModel();
                if (res.ok) {
                  setBoot((prev) =>
                    prev
                      ? {
                          ...prev,
                          settings: res.settings || prev.settings,
                          assets: res.assets || prev.assets,
                        }
                      : prev,
                  );
                }
                return res.ok && res.path ? res.path : null;
              }}
            />
          )}
        </main>
      </div>
    </div>
  );
};
