// Quản lý bản quyền, định danh phần cứng, giới hạn MST, chống tua đồng hồ & đồng bộ Google Sheets nhẹ tải.
// Dùng chung được trong Service Worker (importScripts), Side Panel, Popup và Node unit test.
(function (root) {
  const LICENSE_CACHE_TTL_MS = 15 * 60 * 1000; // 15 phút kiểm tra lại Google Sheets 1 lần
  const GRACE_RETRY_TTL_MS = 5 * 60 * 1000; // 5 phút gia hạn tạm nếu mạng Google chập chờn
  const MAX_OFFLINE_GRACE_MS = 24 * 60 * 60 * 1000; // Tối đa 24h gia hạn nếu đã xác thực trước đó
  const USAGE_SYNC_BATCH_SIZE = 10; // Gom 10 lượt mới đồng bộ lên Sheet 1 lần
  const CLOCK_ROLLBACK_TOLERANCE_MS = 5 * 60 * 1000; // Cảnh báo tua ngược đồng hồ > 5 phút
  const CLOCK_DRIFT_TOLERANCE_MS = 60 * 60 * 1000; // Cảnh báo lệch giờ server > 1 giờ
  const FRESH_VERIFY_WINDOW_MS = 10 * 1000; // Cửa sổ 10 giây ngay sau khi server vừa xác thực

  function getTodayDateKey(nowMs = Date.now()) {
    // Múi giờ Việt Nam (UTC+7) để khớp với ngày trên Google Sheets
    const vnMs = Number(nowMs) + 7 * 60 * 60 * 1000;
    return new Date(vnMs).toISOString().slice(0, 10);
  }

  function normalizeLicenseKey(raw) {
    return String(raw || "")
      .trim()
      .toUpperCase()
      .replace(/[^A-Z0-9-]/g, "");
  }

  function normalizeLicenseApiUrl(raw) {
    return String(raw || "").trim().replace(/\/+$/, "");
  }

  function isValidAppsScriptUrl(url) {
    const clean = normalizeLicenseApiUrl(url);
    return /^https:\/\/script\.(google|googleusercontent)\.com\/.+/i.test(clean);
  }

  /**
   * Khóa cứng URL Google Apps Script:
   * - Nếu config.js (hardcodedDefaultUrl) đã gắn sẵn URL thì BẮT BUỘC dùng URL đó, bỏ qua mọi sửa đổi trong input/storage.
   * - Chỉ dùng input/storage khi config.js để trống (chế độ dev).
   */
  function resolveEffectiveApiUrl(inputUrl, savedUrl, hardcodedDefaultUrl) {
    const locked = normalizeLicenseApiUrl(hardcodedDefaultUrl || "");
    if (locked) return locked;
    return normalizeLicenseApiUrl(inputUrl || savedUrl || "");
  }

  /**
   * Chuẩn hóa Mã số thuế:
   * - Bỏ toàn bộ khoảng trắng.
   * - Bỏ hậu tố -ql (không phân biệt hoa thường).
   * - MST 13 số (0101234567-001 hoặc 0101234567001) chuẩn hóa thành 0101234567-001 và tính là 1 MST riêng.
   */
  function normalizeMst(raw) {
    const cleaned = String(raw || "")
      .trim()
      .replace(/\s+/g, "")
      .replace(/-ql$/i, "");
    if (/^\d{10}-\d{3}$/.test(cleaned)) return cleaned;
    if (/^\d{13}$/.test(cleaned)) return `${cleaned.slice(0, 10)}-${cleaned.slice(10)}`;
    if (/^\d{10}$/.test(cleaned)) return cleaned;
    return "";
  }

  function normalizeMstList(raw) {
    const arr = Array.isArray(raw)
      ? raw
      : String(raw || "")
          .split(/[\s,;]+/)
          .filter(Boolean);
    const seen = new Set();
    const out = [];
    for (const item of arr) {
      const norm = normalizeMst(item);
      if (norm && !seen.has(norm)) {
        seen.add(norm);
        out.push(norm);
      }
    }
    return out;
  }

  function normalizeOsLabel(rawOs) {
    const s = String(rawOs || "").toLowerCase();
    if (s.includes("win")) return "Win";
    if (s.includes("mac") || s.includes("darwin")) return "Mac";
    if (s.includes("cros") || s.includes("chrome")) return "ChromeOS";
    if (s.includes("linux")) return "Linux";
    return "OS";
  }

  function extractShortCpuModel(modelName) {
    const raw = String(modelName || "").replace(/\s+/g, " ").trim();
    if (!raw) return "CPU";

    // Intel Core i3/i5/i7/i9, Core Ultra, Xeon, Pentium, Celeron
    const intelCore = raw.match(/\b(i[3579]-[0-9]{4,5}[A-Z0-9]*|Ultra\s+\d+\s+[0-9]{3}[A-Z0-9]*|Xeon[^\s,@]*|N\d{3,4}|J\d{4}|G\d{4}[A-Z]*)\b/i);
    if (intelCore) return intelCore[1].replace(/\s+/g, " ").trim();

    // AMD Ryzen / Athlon / EPYC
    const amd = raw.match(/\b(Ryzen\s+\d+\s+\d{4}[A-Z0-9]*|Athlon\s+[A-Z0-9-]+|EPYC\s+[A-Z0-9-]+)\b/i);
    if (amd) return amd[1].replace(/\s+/g, " ").trim();

    // Apple Silicon M1/M2/M3/M4
    const apple = raw.match(/\b(Apple\s+M\d+(?:\s+(?:Pro|Max|Ultra))?)\b/i);
    if (apple) return apple[1].replace(/\s+/g, " ").trim();

    const stripped = raw
      .replace(/\(R\)|\(TM\)|CPU|Processor|@\s*[\d.]+\s*GHz|\d+-Core/gi, "")
      .replace(/\s+/g, " ")
      .trim();
    return (stripped || raw).slice(0, 24).trim();
  }

  /**
   * Tính tổng dung lượng (GB) của các ổ cứng cố định (chỉ lấy type === "fixed", bỏ qua USB/ổ rời).
   */
  function computeFixedStorageGb(storageUnits) {
    if (!Array.isArray(storageUnits) || storageUnits.length === 0) return 0;
    let totalBytes = 0;
    for (const unit of storageUnits) {
      if (!unit || typeof unit !== "object") continue;
      if (String(unit.type || "").toLowerCase() !== "fixed") continue;
      const cap = Number(unit.capacity) || 0;
      if (cap > 0) totalBytes += cap;
    }
    if (totalBytes <= 0) return 0;
    return Math.max(1, Math.round(totalBytes / 1_000_000_000));
  }

  /**
   * Chuẩn bị dữ liệu định danh phần cứng ổn định (CPU + RAM GB + OS + tổng dung lượng ổ cứng cố định).
   * Không dùng độ phân giải màn hình để tránh đổi mã khi cắm/rút màn hình rời.
   */
  function buildHardwareProfile(info = {}) {
    const cpu = info.cpu || {};
    const memory = info.memory || {};
    const storage = Array.isArray(info.storage) ? info.storage : [];
    const osLabel = normalizeOsLabel(info.os || info.platformOs || "");

    const cpuModelRaw = String(cpu.modelName || "").replace(/\s+/g, " ").trim();
    const cpuArch = String(cpu.archName || "").trim().toLowerCase();
    const cpuThreads = Math.max(0, Math.round(Number(cpu.numOfProcessors) || 0));
    const ramBytes = Math.max(0, Number(memory.capacity) || 0);
    const ramGb = ramBytes > 0 ? Math.max(1, Math.round(ramBytes / (1024 * 1024 * 1024))) : 0;
    const diskGb = computeFixedStorageGb(storage);

    const shortCpu = extractShortCpuModel(cpuModelRaw);
    const labelParts = [osLabel];
    if (cpuModelRaw || cpuThreads > 0) {
      labelParts.push(cpuThreads > 0 ? `${shortCpu} (${cpuThreads}T)` : shortCpu);
    }
    if (ramGb > 0) labelParts.push(`${ramGb}GB`);
    if (diskGb > 0) labelParts.push(`${diskGb}GB SSD/HDD`);

    const seed = `taxcap-hw-v1|${osLabel}|${cpuArch}|${cpuThreads}|${cpuModelRaw.toLowerCase()}|${ramGb}|${diskGb}`;
    const hasHardwareSignal = Boolean(cpuModelRaw || cpuThreads > 0 || ramGb > 0 || diskGb > 0);

    return {
      osLabel,
      cpuModelRaw,
      cpuArch,
      cpuThreads,
      ramGb,
      diskGb,
      deviceLabel: labelParts.join(" · "),
      seed,
      hasHardwareSignal,
    };
  }

  function fallbackHashHex(str) {
    let h1 = 0x811c9dc5;
    let h2 = 0x9e3779b9;
    for (let i = 0; i < str.length; i++) {
      const c = str.charCodeAt(i);
      h1 ^= c;
      h1 = Math.imul(h1, 0x01000193);
      h2 ^= c + i;
      h2 = Math.imul(h2, 0x85ebca6b);
    }
    return (h1 >>> 0).toString(16).padStart(8, "0") + (h2 >>> 0).toString(16).padStart(8, "0");
  }

  async function computeHardwareFingerprint(info = {}) {
    const profile = buildHardwareProfile(info);
    let hex = "";
    try {
      if (typeof crypto !== "undefined" && crypto.subtle && typeof TextEncoder !== "undefined") {
        const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(profile.seed));
        hex = Array.from(new Uint8Array(buf))
          .map((b) => b.toString(16).padStart(2, "0"))
          .join("");
      }
    } catch {
      hex = "";
    }
    if (!hex) hex = fallbackHashHex(profile.seed);
    return {
      deviceId: `hw_${hex.slice(0, 12)}`,
      deviceLabel: profile.deviceLabel,
      profile,
    };
  }

  function createEmptyLicenseState(defaultApiUrl = "", preservedLastSeenMs = 0) {
    return {
      licenseKey: "",
      licenseApiUrl: normalizeLicenseApiUrl(defaultApiUrl),
      userName: "",
      status: "UNACTIVATED", // UNACTIVATED | ACTIVE | LOCKED | EXPIRED | DEVICE_LIMIT | NOT_FOUND | ERROR
      expiresAt: "",
      maxDevices: 1,
      deviceCount: 0,
      maxMst: 0,
      mstList: [],
      deviceLabels: [],
      dailyLimit: 0,
      baseUsedToday: 0,
      usedDate: "",
      totalSolved: 0,
      captchaCount: 0,
      hddtCount: 0,
      hosoCount: 0,
      pendingUsageDelta: 0,
      pendingCaptchaDelta: 0,
      pendingHddtDelta: 0,
      pendingHosoDelta: 0,
      verifiedAt: 0,
      cacheExpiresAt: 0,
      lastSeenMs: Math.max(0, Number(preservedLastSeenMs) || 0),
      lastServerNowMs: 0,
      serverClockOffsetMs: 0,
      lastVerifyOk: false,
      lastError: "",
      lastReason: "",
    };
  }

  function normalizeLicenseState(raw, defaultApiUrl = "") {
    const lockedUrl = normalizeLicenseApiUrl(defaultApiUrl);
    const base = createEmptyLicenseState(lockedUrl);
    if (!raw || typeof raw !== "object") return base;

    const pendingCaptchaDelta = Math.max(0, Number(raw.pendingCaptchaDelta) || 0);
    const pendingHddtDelta = Math.max(0, Number(raw.pendingHddtDelta) || 0);
    const pendingHosoDelta = Math.max(0, Number(raw.pendingHosoDelta) || 0);
    const rawPendingTotal = Math.max(0, Number(raw.pendingUsageDelta) || 0);
    const sumPending = pendingCaptchaDelta + pendingHddtDelta + pendingHosoDelta;
    const effectivePendingCaptcha =
      sumPending === 0 && rawPendingTotal > 0 ? rawPendingTotal : pendingCaptchaDelta;
    const effectivePendingTotal = Math.max(rawPendingTotal, sumPending);

    return {
      ...base,
      ...raw,
      licenseKey: normalizeLicenseKey(raw.licenseKey),
      licenseApiUrl: resolveEffectiveApiUrl("", raw.licenseApiUrl, lockedUrl),
      maxDevices: Math.max(1, Number(raw.maxDevices) || 1),
      deviceCount: Math.max(0, Number(raw.deviceCount) || 0),
      maxMst: Math.max(0, Number(raw.maxMst) || 0),
      mstList: normalizeMstList(raw.mstList),
      deviceLabels: Array.isArray(raw.deviceLabels)
        ? raw.deviceLabels.map((s) => String(s || "").trim()).filter(Boolean)
        : [],
      dailyLimit: Math.max(0, Number(raw.dailyLimit) || 0),
      baseUsedToday: Math.max(0, Number(raw.baseUsedToday) || 0),
      totalSolved: Math.max(0, Number(raw.totalSolved) || 0),
      captchaCount: Math.max(0, Number(raw.captchaCount) || 0),
      hddtCount: Math.max(0, Number(raw.hddtCount) || 0),
      hosoCount: Math.max(0, Number(raw.hosoCount) || 0),
      pendingUsageDelta: effectivePendingTotal,
      pendingCaptchaDelta: effectivePendingCaptcha,
      pendingHddtDelta,
      pendingHosoDelta,
      verifiedAt: Number(raw.verifiedAt) || 0,
      cacheExpiresAt: Number(raw.cacheExpiresAt) || 0,
      lastSeenMs: Math.max(0, Number(raw.lastSeenMs) || 0),
      lastServerNowMs: Math.max(0, Number(raw.lastServerNowMs) || 0),
      serverClockOffsetMs: Number(raw.serverClockOffsetMs) || 0,
      lastVerifyOk: Boolean(raw.lastVerifyOk),
    };
  }

  function isExpiredDate(expiresAt, todayKey) {
    const clean = String(expiresAt || "").trim().toUpperCase();
    if (!clean || clean === "FOREVER" || clean === "VĨNH VIỄN") return false;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(clean)) return false;
    return todayKey > clean;
  }

  function formatStatusMessage(reason, fallback) {
    switch (reason) {
      case "UNACTIVATED":
        return "Chưa nhập mã kích hoạt — hãy kích hoạt để sử dụng.";
      case "NOT_FOUND":
        return "Mã kích hoạt không tồn tại trên hệ thống.";
      case "LOCKED":
        return "Tài khoản đã bị Admin tạm khóa.";
      case "EXPIRED":
        return "Mã kích hoạt đã hết hạn sử dụng.";
      case "DEVICE_LIMIT":
        return "Mã này đã đạt giới hạn số thiết bị cho phép. Liên hệ Admin để Reset thiết bị.";
      case "MST_LIMIT":
        return "Mã kích hoạt đã đạt giới hạn số lượng Mã số thuế cho phép.";
      case "DAILY_LIMIT":
        return "Bạn đã dùng hết hạn mức lượt trong ngày hôm nay.";
      case "CLOCK_TAMPER":
        return "Phát hiện đồng hồ máy tính bị chỉnh lệch — cần xác thực lại với máy chủ.";
      case "NO_API_URL":
        return "Chưa cấu hình URL Google Apps Script.";
      default:
        return fallback || "Không thể xác thực mã kích hoạt.";
    }
  }

  function detectClockAnomaly(state, nowMs) {
    const rollback =
      state.lastSeenMs > 0 && nowMs < state.lastSeenMs - CLOCK_ROLLBACK_TOLERANCE_MS;
    const serverDrift =
      state.lastServerNowMs > 0 &&
      Math.abs(state.serverClockOffsetMs) > CLOCK_DRIFT_TOLERANCE_MS;
    const behindServer =
      state.lastServerNowMs > 0 &&
      nowMs < state.lastServerNowMs - CLOCK_ROLLBACK_TOLERANCE_MS;
    return {
      rollback,
      serverDrift,
      behindServer,
      tampered: rollback || serverDrift || behindServer,
    };
  }

  function evaluateLocalLicense(rawState, nowMs = Date.now()) {
    const state = normalizeLicenseState(rawState);
    const clock = detectClockAnomaly(state, nowMs);
    // Luôn lấy mốc thời gian cao nhất (giờ máy, lastSeenMs, giờ server) để chặn tua ngược đồng hồ vượt expiresAt
    const effectiveNowMs = Math.max(nowMs, state.lastSeenMs || 0, state.lastServerNowMs || 0);
    const today = getTodayDateKey(effectiveNowMs);

    if (!state.licenseKey) {
      return {
        unlocked: false,
        needsRefresh: false,
        clockTampered: false,
        reason: "UNACTIVATED",
        message: formatStatusMessage("UNACTIVATED"),
        effectiveUsedToday: 0,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    if (state.status === "LOCKED" || state.lastReason === "LOCKED") {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: clock.tampered,
        reason: "LOCKED",
        message: state.lastError || formatStatusMessage("LOCKED"),
        effectiveUsedToday: state.baseUsedToday,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    if (state.status === "NOT_FOUND" || state.lastReason === "NOT_FOUND") {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: clock.tampered,
        reason: "NOT_FOUND",
        message: state.lastError || formatStatusMessage("NOT_FOUND"),
        effectiveUsedToday: 0,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    if (state.status === "DEVICE_LIMIT" || state.lastReason === "DEVICE_LIMIT") {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: clock.tampered,
        reason: "DEVICE_LIMIT",
        message: state.lastError || formatStatusMessage("DEVICE_LIMIT"),
        effectiveUsedToday: 0,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    if (
      state.status === "EXPIRED" ||
      state.lastReason === "EXPIRED" ||
      (state.lastVerifyOk && isExpiredDate(state.expiresAt, today))
    ) {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: clock.tampered,
        reason: "EXPIRED",
        message: state.lastError || formatStatusMessage("EXPIRED"),
        effectiveUsedToday: 0,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    if (!state.lastVerifyOk) {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: clock.tampered,
        reason: state.lastReason || "UNVERIFIED",
        message: state.lastError || formatStatusMessage("UNACTIVATED"),
        effectiveUsedToday: 0,
        remainingToday: null,
        msUntilRefresh: 0,
      };
    }

    // Chống tua ngược đồng hồ (>5 phút so với lastSeenMs) hoặc lệch giờ server > 1 giờ:
    // Hủy cache cục bộ ngay lập tức, bắt buộc gọi server xác thực lại (chỉ cho qua cửa sổ rất ngắn ngay sau khi server vừa trả ok:true).
    const justVerifiedByServer =
      state.verifiedAt > 0 && nowMs >= state.verifiedAt && nowMs - state.verifiedAt <= FRESH_VERIFY_WINDOW_MS;
    if (clock.rollback || (clock.tampered && !justVerifiedByServer)) {
      return {
        unlocked: false,
        needsRefresh: true,
        clockTampered: true,
        reason: "CLOCK_TAMPER",
        message: formatStatusMessage("CLOCK_TAMPER"),
        effectiveUsedToday: state.baseUsedToday + state.pendingUsageDelta,
        remainingToday:
          state.dailyLimit > 0
            ? Math.max(0, state.dailyLimit - (state.baseUsedToday + state.pendingUsageDelta))
            : null,
        msUntilRefresh: 0,
      };
    }

    const baseToday = state.usedDate === today ? state.baseUsedToday : 0;
    const effectiveUsedToday = baseToday + state.pendingUsageDelta;
    const remainingToday =
      state.dailyLimit > 0 ? Math.max(0, state.dailyLimit - effectiveUsedToday) : null;

    if (state.dailyLimit > 0 && effectiveUsedToday >= state.dailyLimit) {
      return {
        unlocked: false,
        needsRefresh: nowMs >= state.cacheExpiresAt,
        clockTampered: clock.tampered,
        reason: "DAILY_LIMIT",
        message: formatStatusMessage("DAILY_LIMIT"),
        effectiveUsedToday,
        remainingToday: 0,
        msUntilRefresh: Math.max(0, state.cacheExpiresAt - nowMs),
      };
    }

    const msUntilRefresh = clock.tampered ? 0 : Math.max(0, state.cacheExpiresAt - nowMs);
    const needsRefresh =
      clock.tampered ||
      nowMs >= state.cacheExpiresAt ||
      state.pendingUsageDelta >= USAGE_SYNC_BATCH_SIZE ||
      (state.usedDate && state.usedDate !== today);

    return {
      unlocked: true,
      needsRefresh,
      clockTampered: clock.tampered,
      reason: "ACTIVE",
      message: "Đang hoạt động",
      effectiveUsedToday,
      remainingToday,
      msUntilRefresh,
    };
  }

  function checkMstAccess(rawState, rawMst) {
    const state = normalizeLicenseState(rawState);
    const mst = normalizeMst(rawMst);
    if (!mst) {
      return {
        allowed: true,
        mst: "",
        needsRegister: false,
        maxMst: state.maxMst,
        mstList: state.mstList,
      };
    }
    if (state.mstList.includes(mst)) {
      return {
        allowed: true,
        mst,
        needsRegister: false,
        maxMst: state.maxMst,
        mstList: state.mstList,
      };
    }
    if (state.maxMst === 0) {
      return {
        allowed: true,
        mst,
        needsRegister: state.mstList.length < 50,
        maxMst: 0,
        mstList: state.mstList,
      };
    }
    if (state.mstList.length < state.maxMst) {
      return {
        allowed: true,
        mst,
        needsRegister: true,
        maxMst: state.maxMst,
        mstList: state.mstList,
      };
    }
    return {
      allowed: false,
      reason: "MST_LIMIT",
      mst,
      needsRegister: false,
      maxMst: state.maxMst,
      mstList: state.mstList,
      message: `Mã kích hoạt chỉ cho phép tối đa ${state.maxMst} MST. MST hiện tại (${mst}) chưa được gắn. Danh sách đã gắn: ${state.mstList.join(", ")}. Liên hệ Admin để Reset hoặc mở rộng MST.`,
    };
  }

  function applyServerVerifyResult(prevRaw, serverData, ctx = {}) {
    const nowMs = Number(ctx.nowMs) || Date.now();
    const hardcodedUrl = ctx.hardcodedApiUrl || "";
    const prev = normalizeLicenseState(prevRaw, hardcodedUrl || ctx.licenseApiUrl);
    const licenseKey = normalizeLicenseKey(ctx.licenseKey || prev.licenseKey);
    const licenseApiUrl = resolveEffectiveApiUrl(
      ctx.licenseApiUrl || "",
      prev.licenseApiUrl,
      hardcodedUrl,
    );
    const sentDelta = Math.max(0, Number(ctx.sentDelta) || 0);
    const sentCaptchaDelta =
      ctx.sentCaptchaDelta !== undefined ? Math.max(0, Number(ctx.sentCaptchaDelta) || 0) : sentDelta;
    const sentHddtDelta = Math.max(0, Number(ctx.sentHddtDelta) || 0);
    const sentHosoDelta = Math.max(0, Number(ctx.sentHosoDelta) || 0);

    const serverNowMs =
      serverData && Number(serverData.serverNowMs) > 0 ? Number(serverData.serverNowMs) : 0;
    const nextLastSeenMs = Math.max(prev.lastSeenMs || 0, nowMs, serverNowMs);
    const nextLastServerNowMs = serverNowMs || prev.lastServerNowMs || 0;
    const nextClockOffsetMs = serverNowMs ? serverNowMs - nowMs : prev.serverClockOffsetMs || 0;
    const clockDrifted = serverNowMs > 0 && Math.abs(serverNowMs - nowMs) > CLOCK_DRIFT_TOLERANCE_MS;
    const referenceMs = serverNowMs || nextLastSeenMs;
    const today = getTodayDateKey(referenceMs);

    if (serverData && serverData.ok === true) {
      const expiresAt = String(serverData.expiresAt || "FOREVER");
      // Luôn đối chiếu ngày hết hạn theo giờ server (nếu có)
      if (isExpiredDate(expiresAt, today)) {
        return {
          ...prev,
          licenseKey,
          licenseApiUrl,
          userName: String(serverData.userName || prev.userName || ""),
          status: "EXPIRED",
          expiresAt,
          lastSeenMs: nextLastSeenMs,
          lastServerNowMs: nextLastServerNowMs,
          serverClockOffsetMs: nextClockOffsetMs,
          verifiedAt: nowMs,
          cacheExpiresAt: 0,
          lastVerifyOk: false,
          lastReason: "EXPIRED",
          lastError: formatStatusMessage("EXPIRED"),
        };
      }

      const remainingCaptcha = Math.max(0, prev.pendingCaptchaDelta - sentCaptchaDelta);
      const remainingHddt = Math.max(0, prev.pendingHddtDelta - sentHddtDelta);
      const remainingHoso = Math.max(0, prev.pendingHosoDelta - sentHosoDelta);
      const remainingPending = Math.max(
        0,
        prev.pendingUsageDelta - sentDelta,
        remainingCaptcha + remainingHddt + remainingHoso,
      );

      return {
        ...prev,
        licenseKey,
        licenseApiUrl,
        userName: String(serverData.userName || prev.userName || ""),
        status: "ACTIVE",
        expiresAt,
        maxDevices: Math.max(1, Number(serverData.maxDevices) || 1),
        deviceCount: Math.max(1, Number(serverData.deviceCount) || 1),
        maxMst:
          serverData.maxMst !== undefined
            ? Math.max(0, Number(serverData.maxMst) || 0)
            : prev.maxMst,
        mstList:
          serverData.mstList !== undefined
            ? normalizeMstList(serverData.mstList)
            : prev.mstList,
        deviceLabels: Array.isArray(serverData.deviceLabels)
          ? serverData.deviceLabels.map((s) => String(s || "").trim()).filter(Boolean)
          : prev.deviceLabels,
        dailyLimit: Math.max(0, Number(serverData.dailyLimit) || 0),
        baseUsedToday: Math.max(0, Number(serverData.usedToday) || 0),
        usedDate: String(serverData.usedDate || today),
        totalSolved: Math.max(0, Number(serverData.totalSolved) || 0),
        captchaCount:
          serverData.captchaCount !== undefined
            ? Math.max(0, Number(serverData.captchaCount) || 0)
            : prev.captchaCount,
        hddtCount:
          serverData.hddtCount !== undefined
            ? Math.max(0, Number(serverData.hddtCount) || 0)
            : prev.hddtCount,
        hosoCount:
          serverData.hosoCount !== undefined
            ? Math.max(0, Number(serverData.hosoCount) || 0)
            : prev.hosoCount,
        pendingUsageDelta: remainingPending,
        pendingCaptchaDelta: remainingCaptcha,
        pendingHddtDelta: remainingHddt,
        pendingHosoDelta: remainingHoso,
        verifiedAt: nowMs,
        // Nếu đồng hồ máy tính lệch > 1 giờ so với server -> không cấp cache 15 phút
        cacheExpiresAt: clockDrifted ? 0 : nowMs + LICENSE_CACHE_TTL_MS,
        lastSeenMs: nextLastSeenMs,
        lastServerNowMs: nextLastServerNowMs,
        serverClockOffsetMs: nextClockOffsetMs,
        lastVerifyOk: true,
        lastError: "",
        lastReason: "ACTIVE",
      };
    }

    // Lỗi mạng / Google Sheets quá tải tạm thời -> chỉ gia hạn tạm nếu đồng hồ không bị lệch/tua ngược
    if (serverData && serverData.networkError) {
      const clock = detectClockAnomaly(prev, nowMs);
      const withinGrace =
        !clock.tampered &&
        prev.lastVerifyOk &&
        prev.licenseKey === licenseKey &&
        nowMs - prev.verifiedAt < MAX_OFFLINE_GRACE_MS &&
        !isExpiredDate(prev.expiresAt, today);

      if (withinGrace) {
        return {
          ...prev,
          licenseKey,
          licenseApiUrl,
          lastSeenMs: nextLastSeenMs,
          cacheExpiresAt: nowMs + GRACE_RETRY_TTL_MS,
          lastError: serverData.message || "Tạm mất kết nối Google Sheets (đang dùng bộ nhớ đệm)",
        };
      }
      return {
        ...prev,
        licenseKey,
        licenseApiUrl,
        lastSeenMs: nextLastSeenMs,
        lastVerifyOk: false,
        status: "ERROR",
        lastReason: "NETWORK_ERROR",
        lastError: serverData.message || "Không kết nối được Google Apps Script.",
        cacheExpiresAt: 0,
      };
    }

    // MST_LIMIT chỉ chặn MST vượt hạn mức ở Tab 1/2, KHÔNG khóa key (Tab 3 Captcha và các MST đã gắn vẫn chạy)
    const reason = String(serverData?.reason || "ERROR").toUpperCase();
    if (reason === "MST_LIMIT") {
      return {
        ...prev,
        licenseKey,
        licenseApiUrl,
        maxMst:
          serverData?.maxMst !== undefined
            ? Math.max(0, Number(serverData.maxMst) || 0)
            : prev.maxMst,
        mstList:
          serverData?.mstList !== undefined
            ? normalizeMstList(serverData.mstList)
            : prev.mstList,
        lastSeenMs: nextLastSeenMs,
        lastServerNowMs: nextLastServerNowMs,
        serverClockOffsetMs: nextClockOffsetMs,
        verifiedAt: nowMs,
      };
    }

    // Máy chủ Google Sheets từ chối rõ ràng (LOCKED, EXPIRED, NOT_FOUND, DEVICE_LIMIT, DAILY_LIMIT)
    const msg = String(serverData?.message || formatStatusMessage(reason));
    return {
      ...prev,
      licenseKey,
      licenseApiUrl,
      userName: String(serverData?.userName || prev.userName || ""),
      status: reason,
      expiresAt: String(serverData?.expiresAt || prev.expiresAt || ""),
      maxDevices: Math.max(1, Number(serverData?.maxDevices) || prev.maxDevices || 1),
      deviceCount: Math.max(0, Number(serverData?.deviceCount) || prev.deviceCount || 0),
      maxMst:
        serverData?.maxMst !== undefined
          ? Math.max(0, Number(serverData.maxMst) || 0)
          : prev.maxMst,
      mstList:
        serverData?.mstList !== undefined
          ? normalizeMstList(serverData.mstList)
          : prev.mstList,
      dailyLimit: Math.max(0, Number(serverData?.dailyLimit) ?? prev.dailyLimit),
      baseUsedToday: Math.max(0, Number(serverData?.usedToday) ?? prev.baseUsedToday),
      usedDate: String(serverData?.usedDate || prev.usedDate || today),
      lastSeenMs: nextLastSeenMs,
      lastServerNowMs: nextLastServerNowMs,
      serverClockOffsetMs: nextClockOffsetMs,
      lastVerifyOk: reason === "DAILY_LIMIT", // DAILY_LIMIT vẫn giữ thông tin user nhưng evaluateLocalLicense sẽ chặn
      verifiedAt: nowMs,
      cacheExpiresAt: nowMs + (reason === "DAILY_LIMIT" && !clockDrifted ? LICENSE_CACHE_TTL_MS : 0),
      lastReason: reason,
      lastError: msg,
    };
  }

  function incrementPendingUsage(rawState, amount = 1, nowMs = Date.now(), feature = "captcha") {
    const state = normalizeLicenseState(rawState);
    const effectiveNowMs = Math.max(nowMs, state.lastSeenMs || 0, state.lastServerNowMs || 0);
    const today = getTodayDateKey(effectiveNowMs);
    const inc = Math.max(1, Number(amount) || 1);
    const kind = feature === "hddt" || feature === "hoso" ? feature : "captcha";

    const nextPendingCaptcha = state.pendingCaptchaDelta + (kind === "captcha" ? inc : 0);
    const nextPendingHddt = state.pendingHddtDelta + (kind === "hddt" ? inc : 0);
    const nextPendingHoso = state.pendingHosoDelta + (kind === "hoso" ? inc : 0);
    const nextPendingTotal = state.pendingUsageDelta + inc;
    const nextLastSeenMs = Math.max(state.lastSeenMs || 0, nowMs);

    if (state.usedDate && state.usedDate !== today) {
      return {
        ...state,
        baseUsedToday: 0,
        usedDate: today,
        lastSeenMs: nextLastSeenMs,
        pendingUsageDelta: nextPendingTotal,
        pendingCaptchaDelta: nextPendingCaptcha,
        pendingHddtDelta: nextPendingHddt,
        pendingHosoDelta: nextPendingHoso,
      };
    }
    return {
      ...state,
      usedDate: state.usedDate || today,
      lastSeenMs: nextLastSeenMs,
      pendingUsageDelta: nextPendingTotal,
      pendingCaptchaDelta: nextPendingCaptcha,
      pendingHddtDelta: nextPendingHddt,
      pendingHosoDelta: nextPendingHoso,
    };
  }

  const exported = {
    LICENSE_CACHE_TTL_MS,
    GRACE_RETRY_TTL_MS,
    USAGE_SYNC_BATCH_SIZE,
    CLOCK_ROLLBACK_TOLERANCE_MS,
    CLOCK_DRIFT_TOLERANCE_MS,
    getTodayDateKey,
    normalizeLicenseKey,
    normalizeLicenseApiUrl,
    isValidAppsScriptUrl,
    resolveEffectiveApiUrl,
    normalizeMst,
    normalizeMstList,
    normalizeOsLabel,
    extractShortCpuModel,
    computeFixedStorageGb,
    buildHardwareProfile,
    computeHardwareFingerprint,
    createEmptyLicenseState,
    normalizeLicenseState,
    isExpiredDate,
    formatStatusMessage,
    detectClockAnomaly,
    evaluateLocalLicense,
    checkMstAccess,
    applyServerVerifyResult,
    incrementPendingUsage,
  };

  root.TaxCapLicense = exported;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = exported;
  }
})(typeof self !== "undefined" ? self : globalThis);
