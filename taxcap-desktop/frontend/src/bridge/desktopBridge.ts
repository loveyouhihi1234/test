import type {
  AppSettings,
  AuthActionResult,
  AuthPortal,
  BatchStartResult,
  BootstrapPayload,
  CompanyRecord,
  CompanySaveInput,
  HosoDownloadResult,
  HosoKind,
  HosoRow,
  HosoSearchResult,
  HosoSource,
  InvoiceRow,
  LicenseStatusPayload,
  SessionStatusMap,
} from "../types";
import {
  generatePreviewHoso,
  generatePreviewInvoices,
  normalizeMst,
  validateHosoDateRange,
} from "../utils/accounting";

declare global {
  interface Window {
    pywebview?: {
      api?: Record<string, (...args: unknown[]) => Promise<unknown>>;
    };
  }
}

const HARDCODED_API_URL =
  "https://script.google.com/macros/s/AKfycbzWLgZ-zsMHmkPYzoAbFHgmXWf6KuyzFX3myRXSoZfS05J0Lag6iRuGzWZjwBD8WiT8/exec";

const PREVIEW_COMPANIES_KEY = "taxcap_desktop_preview_companies_v1";
const PREVIEW_SETTINGS_KEY = "taxcap_desktop_preview_settings_v1";
const PREVIEW_LICENSE_KEY = "taxcap_desktop_preview_license_v1";

// Kho phiên tạm thuần RAM cho chế độ xem trước trình duyệt (KHÔNG lưu localStorage)
const previewRamSessions: SessionStatusMap = {};

function clonePreviewSessions(): SessionStatusMap {
  return JSON.parse(JSON.stringify(previewRamSessions)) as SessionStatusMap;
}

function hasPyWebView(): boolean {
  return typeof window !== "undefined" && Boolean(window.pywebview?.api);
}

function waitForPyWebViewReady(timeoutMs = 1200): Promise<boolean> {
  if (hasPyWebView()) return Promise.resolve(true);
  if (typeof window === "undefined") return Promise.resolve(false);
  // Chỉ đợi khi có dấu hiệu PyWebView hoặc chạy qua file:// / 127.0.0.1 cổng ngẫu nhiên của PyWebView
  const isLikelyDesktop =
    Boolean(window.pywebview) ||
    window.location.protocol === "file:" ||
    (window.location.hostname === "127.0.0.1" && window.location.port !== "3000");
  if (!isLikelyDesktop) return Promise.resolve(false);

  return new Promise<boolean>((resolve) => {
    let settled = false;
    const finish = (ready: boolean) => {
      if (settled) return;
      settled = true;
      window.removeEventListener("pywebviewready", onReady);
      resolve(ready);
    };
    const onReady = () => finish(hasPyWebView());
    window.addEventListener("pywebviewready", onReady, { once: true });
    window.setTimeout(() => finish(hasPyWebView()), timeoutMs);
  });
}

function isAutostartMode(): boolean {
  if (typeof window === "undefined") return false;
  const params = new URLSearchParams(window.location.search);
  return params.get("autostart") === "1";
}

function defaultPreviewCompanies(): CompanyRecord[] {
  const now = Date.now();
  return [
    {
      mst: "0101234567",
      name: "Công ty TNHH Thương mại & Dịch vụ An Phát",
      entityType: "DN",
      hddtUsername: "0101234567",
      hasHddtPassword: true,
      dvcUsername: "0101234567-ql",
      hasDvcPassword: true,
      webviewProfileDir: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\webview_profiles\\0101234567",
      notes: "Khách hàng kê khai theo quý — ưu tiên xuất PDF Trống đồng 53%",
      lastSyncAt: now - 3600_000,
      createdAt: now - 86400_000 * 14,
      updatedAt: now - 3600_000,
    },
    {
      mst: "0309876543-001",
      name: "Chi nhánh Công ty CP Xây dựng Minh Quang",
      entityType: "DN",
      hddtUsername: "0309876543-001",
      hasHddtPassword: true,
      dvcUsername: "0309876543-001-ql",
      hasDvcPassword: true,
      webviewProfileDir: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\webview_profiles\\0309876543_001",
      notes: "Có nhiều hóa đơn điều chỉnh/thay thế",
      lastSyncAt: now - 86400_000 * 2,
      createdAt: now - 86400_000 * 30,
      updatedAt: now - 86400_000 * 2,
    },
    {
      mst: "8045123987",
      name: "Hộ kinh doanh Cửa hàng Vật tư Hoàng Nam",
      entityType: "HKD",
      hddtUsername: "8045123987",
      hasHddtPassword: true,
      dvcUsername: "8045123987",
      hasDvcPassword: false,
      webviewProfileDir: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\webview_profiles\\8045123987",
      notes: "Xuất Bảng kê HĐKD (01-2) thay cho Tờ khai 01/GTGT",
      lastSyncAt: 0,
      createdAt: now - 86400_000 * 5,
      updatedAt: now - 86400_000 * 5,
    },
  ];
}

function defaultPreviewSettings(): AppSettings {
  return {
    outputDir: "C:\\Users\\KeToan\\Documents\\TaxCapDesktop",
    onnxModelPath: "",
    pdfScaleMode: "fixed_53",
    pdfFixedScale: 53,
    pdfWorkerCount: 3,
    pdfInsertBlankDuplex: true,
    patientMode: true,
    delayMs: 2000,
    bgImageCached: false,
    signImageCached: false,
  };
}

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, val: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(val));
  } catch {
    // Bỏ qua lỗi giới hạn bộ nhớ trình duyệt
  }
}

function buildPreviewLicenseStatus(unlocked: boolean, key = ""): LicenseStatusPayload {
  const now = Date.now();
  const profile = {
    osLabel: "Win",
    cpuModelRaw: "12th Gen Intel(R) Core(TM) i5-12400",
    cpuArch: "x86_64",
    cpuThreads: 12,
    ramGb: 16,
    diskGb: 512,
    deviceLabel: "Win · i5-12400 (12T) · 16GB · 512GB SSD/HDD",
    seed: "taxcap-hw-v1|Win|x86_64|12|12th gen intel(r) core(tm) i5-12400|16|512",
    hasHardwareSignal: true,
  };
  return {
    ok: unlocked,
    deviceId: "hw_a84f19c2e03b",
    deviceLabel: profile.deviceLabel,
    profile,
    license: {
      licenseKey: unlocked ? key || "TC-DESKTOP-PREVIEW" : "",
      licenseApiUrl: HARDCODED_API_URL,
      userName: unlocked ? "Phòng Kế toán Nội bộ" : "",
      status: unlocked ? "ACTIVE" : "UNACTIVATED",
      expiresAt: unlocked ? "FOREVER" : "",
      maxDevices: 2,
      deviceCount: unlocked ? 1 : 0,
      maxMst: 0,
      mstList: ["0101234567", "0309876543-001", "8045123987"],
      dailyLimit: 0,
      baseUsedToday: unlocked ? 18 : 0,
      usedDate: new Date().toISOString().slice(0, 10),
      totalSolved: unlocked ? 1246 : 0,
      captchaCount: unlocked ? 842 : 0,
      hddtCount: unlocked ? 314 : 0,
      hosoCount: unlocked ? 90 : 0,
      pendingUsageDelta: 0,
      pendingHddtDelta: 0,
      pendingHosoDelta: 0,
      verifiedAt: unlocked ? now : 0,
      cacheExpiresAt: unlocked ? now + 15 * 60 * 1000 : 0,
      lastVerifyOk: unlocked,
      lastError: "",
      lastReason: unlocked ? "ACTIVE" : "UNACTIVATED",
    },
    evaluation: {
      unlocked,
      needsRefresh: false,
      clockTampered: false,
      reason: unlocked ? "ACTIVE" : "UNACTIVATED",
      message: unlocked
        ? "Đang hoạt động"
        : "Chưa nhập mã kích hoạt — hãy kích hoạt để sử dụng.",
      effectiveUsedToday: unlocked ? 18 : 0,
      remainingToday: null,
      msUntilRefresh: unlocked ? 15 * 60 * 1000 : 0,
    },
    defaultApiUrl: HARDCODED_API_URL,
    apiUrlLocked: true,
  };
}

export const desktopBridge = {
  isDesktopRuntime(): boolean {
    return hasPyWebView();
  },

  async getBootstrapState(): Promise<BootstrapPayload> {
    await waitForPyWebViewReady();
    if (hasPyWebView()) {
      const res = (await window.pywebview!.api!.get_bootstrap_state()) as BootstrapPayload;
      return { ...res, runtimeMode: "pywebview" };
    }

    const storedLic = readJson<{ unlocked: boolean; key: string } | null>(PREVIEW_LICENSE_KEY, null);
    const unlocked = storedLic ? storedLic.unlocked : isAutostartMode();
    const companies = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const settings = readJson<AppSettings>(PREVIEW_SETTINGS_KEY, defaultPreviewSettings());

    return {
      ok: true,
      appName: "TaxCap Desktop",
      appVersion: "1.0.0",
      dpapiBackend: "windows-dpapi",
      runtimeMode: "browser-preview",
      licenseStatus: buildPreviewLicenseStatus(unlocked, storedLic?.key || ""),
      settings,
      companies,
      assets: {
        assetsDir: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets",
        onnxReady: Boolean(settings.onnxModelPath),
        onnxPath: settings.onnxModelPath,
        bgImageReady: settings.bgImageCached,
        bgImagePath: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets\\viewinvoice-bg.jpg",
        signImageReady: settings.signImageCached,
        signImagePath: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets\\sign-check.jpg",
      },
      sessionStatuses: clonePreviewSessions(),
      captchaSolver: {
        ok: true,
        svg: { ready: true, templateCount: 62, signatureCount: 30 },
        onnx: {
          ready: Boolean(settings.onnxModelPath),
          modelReady: Boolean(settings.onnxModelPath),
          modelPath: settings.onnxModelPath,
          charsetReady: true,
          charsetLength: 8210,
          runtimeReady: true,
        },
      },
    };
  },

  async activateLicense(licenseKey: string, licenseApiUrl = ""): Promise<LicenseStatusPayload> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.activate_license(
        licenseKey,
        licenseApiUrl,
      )) as LicenseStatusPayload;
    }

    const cleanKey = licenseKey.trim().toUpperCase().replace(/[^A-Z0-9-]/g, "");
    if (!cleanKey) {
      return {
        ...buildPreviewLicenseStatus(false),
        ok: false,
        message: "Vui lòng nhập Mã kích hoạt.",
      };
    }

    // Chế độ xem trước web: cho phép kích hoạt mã DEMO hoặc gọi thẳng Google Apps Script thật
    if (cleanKey === "TC-PREVIEW-DEMO" || cleanKey === "DEMO") {
      writeJson(PREVIEW_LICENSE_KEY, { unlocked: true, key: cleanKey });
      return {
        ...buildPreviewLicenseStatus(true, cleanKey),
        message: "Kích hoạt chế độ xem trước thành công!",
      };
    }

    try {
      const resp = await fetch(HARDCODED_API_URL, {
        method: "POST",
        headers: { "Content-Type": "text/plain;charset=utf-8" },
        body: JSON.stringify({
          action: "verify",
          licenseKey: cleanKey,
          deviceId: "hw_a84f19c2e03b",
          deviceLabel: "Win · i5-12400 (12T) · 16GB · 512GB SSD/HDD",
          delta: 0,
        }),
      });
      const data = await resp.json();
      if (data && data.ok === true) {
        writeJson(PREVIEW_LICENSE_KEY, { unlocked: true, key: cleanKey });
        const status = buildPreviewLicenseStatus(true, cleanKey);
        status.license.userName = String(data.userName || status.license.userName);
        status.license.expiresAt = String(data.expiresAt || "FOREVER");
        return { ...status, message: "Kích hoạt thành công!" };
      }
      return {
        ...buildPreviewLicenseStatus(false),
        ok: false,
        message: String(data?.message || "Mã kích hoạt không hợp lệ trên hệ thống Google Sheets."),
      };
    } catch {
      return {
        ...buildPreviewLicenseStatus(false),
        ok: false,
        message: "Không kết nối được Google Sheets (hoặc nhập mã TC-PREVIEW-DEMO để xem trước giao diện).",
      };
    }
  },

  async refreshLicense(): Promise<LicenseStatusPayload> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.refresh_license()) as LicenseStatusPayload;
    }
    const stored = readJson<{ unlocked: boolean; key: string } | null>(PREVIEW_LICENSE_KEY, null);
    const unlocked = stored ? stored.unlocked : isAutostartMode();
    return {
      ...buildPreviewLicenseStatus(unlocked, stored?.key || ""),
      message: unlocked ? "Đã đồng bộ trạng thái bản quyền." : "Chưa kích hoạt mã bản quyền.",
    };
  },

  async deactivateLicense(): Promise<LicenseStatusPayload> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.deactivate_license()) as LicenseStatusPayload;
    }
    writeJson(PREVIEW_LICENSE_KEY, { unlocked: false, key: "" });
    return buildPreviewLicenseStatus(false);
  },

  async saveCompany(input: CompanySaveInput): Promise<{ ok: boolean; companies?: CompanyRecord[]; message?: string }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.save_company(input)) as {
        ok: boolean;
        companies?: CompanyRecord[];
        message?: string;
      };
    }
    const mst = normalizeMst(input.mst);
    if (!mst) {
      return {
        ok: false,
        message: "Mã số thuế không hợp lệ (phải gồm 10 số hoặc 13 số dạng xxxxxxxxxx-xxx).",
      };
    }
    const list = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const existing = list.find((c) => c.mst === mst);
    const now = Date.now();
    const record: CompanyRecord = {
      mst,
      name: input.name.trim() || existing?.name || `Doanh nghiệp ${mst}`,
      entityType: input.entityType,
      hddtUsername: input.hddtUsername.trim() || mst,
      hasHddtPassword: Boolean(input.hddtPassword) || Boolean(existing?.hasHddtPassword),
      dvcUsername: input.dvcUsername.trim() || `${mst}-ql`,
      hasDvcPassword: Boolean(input.dvcPassword) || Boolean(existing?.hasDvcPassword),
      webviewProfileDir:
        existing?.webviewProfileDir ||
        `C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\webview_profiles\\${mst.replace("-", "_")}`,
      notes: (input.notes || "").trim(),
      lastSyncAt: existing?.lastSyncAt || 0,
      createdAt: existing?.createdAt || now,
      updatedAt: now,
    };
    const next = [record, ...list.filter((c) => c.mst !== mst)];
    writeJson(PREVIEW_COMPANIES_KEY, next);
    return { ok: true, companies: next };
  },

  async deleteCompany(mst: string): Promise<{ ok: boolean; companies: CompanyRecord[] }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.delete_company(mst)) as {
        ok: boolean;
        companies: CompanyRecord[];
      };
    }
    const list = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const next = list.filter((c) => c.mst !== mst);
    writeJson(PREVIEW_COMPANIES_KEY, next);
    return { ok: true, companies: next };
  },

  async listCachedInvoices(mstCty: string, kind = ""): Promise<InvoiceRow[]> {
    if (hasPyWebView()) {
      const res = (await window.pywebview!.api!.list_cached_invoices(mstCty, kind)) as {
        invoices?: InvoiceRow[];
      };
      return res?.invoices || [];
    }
    if (!mstCty) return [];
    return generatePreviewInvoices(mstCty, 5000);
  },

  async listCachedHoso(mstCty: string, source: HosoSource | "" = ""): Promise<HosoRow[]> {
    if (hasPyWebView()) {
      const res = (await window.pywebview!.api!.list_cached_hoso(mstCty, source)) as {
        rows?: HosoRow[];
      };
      return res?.rows || [];
    }
    if (!mstCty) return [];
    return generatePreviewHoso(source === "tdt" ? "tdt" : "dvc");
  },

  async searchHoso(
    mst: string,
    options: {
      source: HosoSource;
      fromDate: string;
      toDate: string;
      maToKhai?: string;
      captcha?: string;
    },
  ): Promise<HosoSearchResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.search_hoso(mst, options)) as HosoSearchResult;
    }

    const check = validateHosoDateRange(options.source, options.fromDate, options.toDate);
    if (!check.ok) {
      return { ok: false, code: "invalid_date_range", message: check.error };
    }
    await new Promise((r) => window.setTimeout(r, 180));
    const list = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const comp = list.find((c) => c.mst === normalizeMst(mst));
    let rows = generatePreviewHoso(options.source);
    if (options.maToKhai && options.maToKhai !== "ALL") {
      rows = rows.filter((r) => r.maToKhai === options.maToKhai);
    }
    return {
      ok: true,
      rows,
      total: rows.length,
      stopped: false,
      companyName: comp?.name || mst,
      message: `Tìm thấy ${rows.length} hồ sơ (${options.source === "dvc" ? "DVC" : "Thuế điện tử"}) cho MST ${mst}.`,
    };
  },

  async downloadHosoRows(
    mst: string,
    options: {
      source: HosoSource;
      ids?: string[];
      kinds: HosoKind[];
      acceptedOnly?: boolean;
      fromDate?: string;
      toDate?: string;
      maToKhai?: string;
      rows?: HosoRow[];
    },
  ): Promise<HosoDownloadResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.download_hoso_rows(mst, options)) as HosoDownloadResult;
    }
    if (!options.kinds.length) {
      return { ok: false, code: "empty_kinds", message: "Hãy chọn ít nhất 1 loại tệp cần tải." };
    }
    await new Promise((r) => window.setTimeout(r, 260));
    const list = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const comp = list.find((c) => c.mst === normalizeMst(mst));
    const settings = readJson<AppSettings>(PREVIEW_SETTINGS_KEY, defaultPreviewSettings());
    const folder = options.source === "dvc" ? "DVC" : "ThueDienTu";
    const companyDir = (comp?.name || mst).replace(/[\\/:*?"<>|]+/g, "_").trim();
    const outDir = `${settings.outputDir}\\HoSoThue\\${companyDir}\\${folder}`;

    const allRows = options.rows?.length ? options.rows : generatePreviewHoso(options.source);
    const idSet = options.ids?.length ? new Set(options.ids) : null;
    const targets = allRows.filter((row) => {
      if (idSet) return idSet.has(row.id);
      if (options.acceptedOnly !== false && /không chấp nhận|từ chối/i.test(row.trangThai)) return false;
      return true;
    });

    let fileCount = 0;
    const rowResults = targets.map((row) => {
      const kindsOut: Partial<Record<HosoKind, { state: "ok" | "warn"; text: string }>> = {};
      for (const k of options.kinds) {
        if (k === "thongbao" && !row.hasThongBao) {
          kindsOut[k] = { state: "warn", text: "Không có thông báo" };
        } else {
          fileCount += 1;
          kindsOut[k] = { state: "ok", text: "1 file" };
        }
      }
      return { id: row.id, maGiaoDich: row.maGiaoDich, kinds: kindsOut };
    });

    return {
      ok: true,
      processedCount: targets.length,
      downloadedFiles: fileCount,
      errorCount: 0,
      outputDir: outDir,
      rowResults,
      message: `Hoàn tất ${targets.length} hồ sơ · ${fileCount} tệp (${folder}).`,
    };
  },

  async saveSettings(
    patch: Partial<AppSettings>,
  ): Promise<{ ok: boolean; settings: AppSettings; assets?: BootstrapPayload["assets"] }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.save_settings(patch)) as {
        ok: boolean;
        settings: AppSettings;
        assets?: BootstrapPayload["assets"];
      };
    }
    const current = readJson<AppSettings>(PREVIEW_SETTINGS_KEY, defaultPreviewSettings());
    const updated = { ...current, ...patch };
    writeJson(PREVIEW_SETTINGS_KEY, updated);
    return {
      ok: true,
      settings: updated,
      assets: {
        assetsDir: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets",
        onnxReady: Boolean(updated.onnxModelPath),
        onnxPath: updated.onnxModelPath,
        bgImageReady: updated.bgImageCached,
        bgImagePath: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets\\viewinvoice-bg.jpg",
        signImageReady: updated.signImageCached,
        signImagePath: "C:\\Users\\KeToan\\AppData\\Roaming\\TaxCapDesktop\\assets\\sign-check.jpg",
      },
    };
  },

  async pickOutputDir(): Promise<{
    ok: boolean;
    path?: string;
    settings?: AppSettings;
    message?: string;
  }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.pick_output_dir()) as {
        ok: boolean;
        path?: string;
        settings?: AppSettings;
        message?: string;
      };
    }
    return {
      ok: false,
      message: "Hộp thoại chọn thư mục Windows sẽ mở tự động khi chạy ứng dụng trên Windows.",
    };
  },

  async pickOnnxModel(): Promise<{
    ok: boolean;
    path?: string;
    settings?: AppSettings;
    assets?: BootstrapPayload["assets"];
    message?: string;
  }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.pick_onnx_model()) as {
        ok: boolean;
        path?: string;
        settings?: AppSettings;
        assets?: BootstrapPayload["assets"];
        message?: string;
      };
    }
    return {
      ok: false,
      message: "Bạn có thể nhập trực tiếp đường dẫn tệp ddddocr_old.onnx hoặc chọn qua hộp thoại trên Windows.",
    };
  },

  async getSessionStatuses(): Promise<SessionStatusMap> {
    if (hasPyWebView()) {
      const res = (await window.pywebview!.api!.get_session_statuses()) as {
        sessionStatuses?: SessionStatusMap;
      };
      return res?.sessionStatuses || {};
    }
    return clonePreviewSessions();
  },

  async testCompanyLogin(
    mst: string,
    portal: AuthPortal = "hddt",
    forceRelogin = true,
  ): Promise<AuthActionResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.test_company_login(
        mst,
        portal,
        forceRelogin,
      )) as AuthActionResult;
    }

    const norm = normalizeMst(mst);
    const list = readJson<CompanyRecord[]>(PREVIEW_COMPANIES_KEY, defaultPreviewCompanies());
    const company = list.find((c) => c.mst === norm);
    if (!company) {
      return { ok: false, code: "company_not_found", message: `Không tìm thấy công ty MST ${mst}.` };
    }

    if (portal === "dvc" || portal === "tdt") {
      if (!company.hasDvcPassword) {
        return {
          ok: false,
          code: "vneid_required",
          requiresWebview: true,
          message:
            "Công ty chưa lưu mật khẩu DVC hoặc cổng yêu cầu VNeID / OTP — hãy dùng Lớp 2 (Mở WebView2 riêng cho MST).",
          sessionStatuses: clonePreviewSessions(),
        };
      }
      const now = Date.now();
      previewRamSessions[norm] = {
        ...(previewRamSessions[norm] || {}),
        [portal]: {
          mst: norm,
          portal,
          layer: 1,
          authenticated: true,
          expired: false,
          hasJwt: false,
          cookieCount: 2,
          expiresAtMs: 0,
          updatedAtMs: now,
          accountLabel: company.dvcUsername || norm,
        },
      };
      return {
        ok: true,
        layer: 1,
        message: `Đăng nhập ${portal.toUpperCase()} Lớp 1 (chế độ xem trước) thành công cho MST ${norm}.`,
        sessionStatuses: clonePreviewSessions(),
      };
    }

    if (!company.hasHddtPassword) {
      return {
        ok: false,
        code: "missing_credentials",
        requiresWebview: false,
        message: "Chưa lưu mật khẩu HĐĐT trong kho DPAPI — hãy cập nhật tài khoản hoặc dán phiên Lớp 3.",
        sessionStatuses: clonePreviewSessions(),
      };
    }

    const now = Date.now();
    previewRamSessions[norm] = {
      ...(previewRamSessions[norm] || {}),
      hddt: {
        mst: norm,
        portal: "hddt",
        layer: 1,
        authenticated: true,
        expired: false,
        hasJwt: true,
        cookieCount: 1,
        expiresAtMs: now + 6 * 3600_000,
        updatedAtMs: now,
        accountLabel: company.hddtUsername || norm,
      },
    };
    return {
      ok: true,
      layer: 1,
      message: `Đăng nhập HĐĐT Lớp 1 (giải Captcha SVG <5ms · chế độ xem trước) thành công cho MST ${norm}.`,
      sessionStatuses: clonePreviewSessions(),
    };
  },

  async openWebviewLogin(mst: string, portal: AuthPortal = "hddt"): Promise<AuthActionResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.open_webview_login(mst, portal)) as AuthActionResult;
    }
    return {
      ok: false,
      code: "desktop_only",
      requiresWebview: true,
      message:
        `Cửa sổ Edge WebView2 độc lập cho MST ${mst} (${portal.toUpperCase()}) chỉ mở trực tiếp trên ứng dụng Windows TaxCapDesktop.exe. ` +
        "Trên bản xem trước web, bạn có thể thử Lớp 3 (Nhập JWT/Cookie tạm).",
      sessionStatuses: clonePreviewSessions(),
    };
  },

  async setManualSession(
    mst: string,
    hddtJwt = "",
    dvcCookie = "",
  ): Promise<AuthActionResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.set_manual_session(
        mst,
        hddtJwt,
        dvcCookie,
      )) as AuthActionResult;
    }

    const norm = normalizeMst(mst);
    if (!norm) return { ok: false, message: "Mã số thuế không hợp lệ." };
    const rawJwt = hddtJwt.trim().replace(/^bearer\s+/i, "");
    const rawCookie = dvcCookie.trim().replace(/^cookie:\s*/i, "");
    if (!rawJwt && !rawCookie) {
      return { ok: false, message: "Vui lòng nhập ít nhất JWT HĐĐT hoặc chuỗi Cookie DVC." };
    }

    const applied: string[] = [];
    const now = Date.now();
    const bucket = { ...(previewRamSessions[norm] || {}) };

    if (rawJwt) {
      if (/[\r\n]/.test(rawJwt) || rawJwt.split(".").length !== 3) {
        return {
          ok: false,
          message: "JWT HĐĐT không đúng định dạng chuẩn 3 đoạn (header.payload.signature).",
        };
      }
      bucket.hddt = {
        mst: norm,
        portal: "hddt",
        layer: 3,
        authenticated: true,
        expired: false,
        hasJwt: true,
        cookieCount: 1,
        expiresAtMs: now + 6 * 3600_000,
        updatedAtMs: now,
        accountLabel: norm,
      };
      applied.push("HDDT");
    }

    if (rawCookie) {
      if (/[\r\n]/.test(rawCookie) || !rawCookie.includes("=")) {
        return {
          ok: false,
          message: "Chuỗi Cookie DVC không hợp lệ (cần định dạng ten=gia_tri; ...).",
        };
      }
      const pairs = rawCookie
        .split(";")
        .map((s) => s.trim())
        .filter((s) => s.includes("="));
      bucket.dvc = {
        mst: norm,
        portal: "dvc",
        layer: 3,
        authenticated: true,
        expired: false,
        hasJwt: false,
        cookieCount: pairs.length,
        expiresAtMs: 0,
        updatedAtMs: now,
        accountLabel: norm,
      };
      applied.push("DVC");
    }

    previewRamSessions[norm] = bucket;
    return {
      ok: true,
      layer: 3,
      message: `Đã nạp phiên tạm Lớp 3 trên RAM cho MST ${norm} (${applied.join(", ")}). Tự xóa khi đóng ứng dụng.`,
      sessionStatuses: clonePreviewSessions(),
    };
  },

  async clearManualSession(mst: string, portal: AuthPortal | "" = ""): Promise<AuthActionResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.clear_manual_session(mst, portal)) as AuthActionResult;
    }
    const norm = normalizeMst(mst);
    if (norm && previewRamSessions[norm]) {
      if (portal) {
        delete previewRamSessions[norm][portal];
      } else {
        delete previewRamSessions[norm];
      }
    }
    return {
      ok: true,
      message: `Đã xóa phiên tạm trên RAM cho MST ${norm || mst}.`,
      sessionStatuses: clonePreviewSessions(),
    };
  },

  async startMultiMstBatch(
    mstList: string[],
    portal: AuthPortal = "hddt",
    options: Record<string, unknown> = {},
  ): Promise<BatchStartResult> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.start_multi_mst_batch(
        mstList,
        portal,
        options,
      )) as BatchStartResult;
    }
    return {
      ok: true,
      batchId: "preview_batch",
      total: mstList.length,
      message: `Khởi chạy lô xem trước cho ${mstList.length} công ty.`,
    };
  },

  async openFolderInExplorer(folderPath: string): Promise<{ ok: boolean; message?: string }> {
    if (hasPyWebView()) {
      return (await window.pywebview!.api!.open_folder_in_explorer(folderPath)) as {
        ok: boolean;
        message?: string;
      };
    }
    return {
      ok: false,
      message: "Nút mở thư mục Windows Explorer hoạt động trực tiếp trên ứng dụng TaxCapDesktop.exe.",
    };
  },

  async requestStop(): Promise<void> {
    if (hasPyWebView()) {
      await window.pywebview!.api!.request_stop();
    }
  },
};
