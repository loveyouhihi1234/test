// Service Worker nền của TaxCap Captcha (Manifest V3)
// Chức năng duy nhất:
// 1. Điều phối giải Captcha cục bộ qua Offscreen Document (ddddocr_old.onnx WASM)
// 2. Xác thực & đồng bộ bản quyền Google Sheets (dùng chung HWID 100% với TaxCap Desktop)
// 3. Lưu thống kê lượt giải trong ngày và hiển thị trạng thái trên icon badge.
// Đã gỡ bỏ hoàn toàn quyền downloads, tải file HĐĐT/Hồ sơ và kiểm tra MST.

importScripts("config.js", "direct-gemini.js", "license.js", "lib/captcha-helpers.js");

const SETTINGS_KEY = "taxcapSettings";
const STATS_KEY = "taxcapStats";
const LICENSE_KEY = "taxcapLicense";
const DEVICE_ID_KEY = "taxcapDeviceId";
const DEVICE_LABEL_KEY = "taxcapDeviceLabel";
const LAST_SEEN_MS_KEY = "taxcapLastSeenMs";
const PAUSE_ALARM = "taxcap-resume";
const OFFSCREEN_URL = "offscreen.html";

let inFlightLicenseSync = null;
let creatingOffscreen = null;
let cachedHardwareInfo = null;

// Mở thẳng Side Panel giao diện Captcha & Bản quyền khi bấm icon tiện ích
// (kèm dự phòng mở cửa sổ popup cho trình duyệt nhân Chromium cũ / Cốc Cốc)
if (chrome.sidePanel?.setPanelBehavior) {
  chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
} else if (chrome.action?.onClicked) {
  chrome.action.onClicked.addListener(() => {
    chrome.windows.create({
      url: chrome.runtime.getURL("sidepanel.html"),
      type: "popup",
      width: 420,
      height: 700,
    });
  });
}

function getHardcodedApiUrl() {
  return self.TaxCapLicense.normalizeLicenseApiUrl(self.TAXCAP_DEFAULTS?.licenseApiUrl || "");
}

function resolveApiUrl(inputUrl = "", savedUrl = "") {
  return self.TaxCapLicense.resolveEffectiveApiUrl(inputUrl, savedUrl, getHardcodedApiUrl());
}

async function getSettings() {
  const res = await chrome.storage.local.get(SETTINGS_KEY);
  const saved = res[SETTINGS_KEY] || {};
  const resolvedUrl = resolveApiUrl("", saved.licenseApiUrl || "");
  return self.TaxCapCaptchaHelpers.mergeCaptchaSettings(self.TAXCAP_DEFAULTS, saved, resolvedUrl);
}

/**
 * Khởi tạo Offscreen Document chạy ONNX Runtime WASM (tối đa 1 document duy nhất theo chuẩn MV3).
 */
async function ensureOffscreenDocument() {
  if (!chrome.offscreen) {
    throw new Error("Trình duyệt chưa hỗ trợ Offscreen Document để chạy ONNX cục bộ.");
  }
  if (typeof chrome.runtime.getContexts === "function") {
    const existing = await chrome.runtime.getContexts({
      contextTypes: ["OFFSCREEN_DOCUMENT"],
      documentUrls: [chrome.runtime.getURL(OFFSCREEN_URL)],
    });
    if (existing && existing.length > 0) return;
  }
  if (!creatingOffscreen) {
    creatingOffscreen = chrome.offscreen
      .createDocument({
        url: OFFSCREEN_URL,
        reasons: ["WORKERS"],
        justification:
          "Chạy mô hình ONNX (ddddocr_old.onnx) giải captcha cục bộ không gửi ảnh ra ngoài.",
      })
      .catch((err) => {
        if (!/Only a single offscreen document/i.test(String(err?.message || err))) {
          throw err;
        }
      })
      .finally(() => {
        creatingOffscreen = null;
      });
  }
  await creatingOffscreen;
}

/**
 * Gửi thông điệp tới Offscreen Document và luôn chuẩn hóa lỗi trả về.
 */
function sendToOffscreen(payload) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(payload, (response) => {
        if (chrome.runtime.lastError) {
          resolve(
            self.TaxCapCaptchaHelpers.normalizeOffscreenCommError(
              chrome.runtime.lastError.message,
              "Lỗi liên lạc Offscreen ONNX",
            ),
          );
          return;
        }
        resolve(
          response ||
            self.TaxCapCaptchaHelpers.normalizeOffscreenCommError(
              "",
              "Offscreen ONNX không phản hồi",
            ),
        );
      });
    } catch (err) {
      resolve(
        self.TaxCapCaptchaHelpers.normalizeOffscreenCommError(
          err?.message || err,
          "Lỗi Offscreen ONNX",
        ),
      );
    }
  });
}

function callChromeApi(fn) {
  return new Promise((resolve) => {
    try {
      if (typeof fn !== "function") {
        resolve(null);
        return;
      }
      const maybePromise = fn((result) => resolve(result || null));
      if (maybePromise && typeof maybePromise.then === "function") {
        maybePromise.then((r) => resolve(r || null)).catch(() => resolve(null));
      }
    } catch {
      resolve(null);
    }
  });
}

/**
 * Sinh mã thiết bị phần cứng (HWID `hw_<sha256[:12]>`) cố định theo máy.
 * Thuật toán trong license.js được đồng bộ 100% với TaxCap Desktop để 1 máy tính
 * chạy cả 2 sản phẩm chỉ bị tính là 1 thiết bị duy nhất trên Google Sheets.
 */
async function ensureDeviceInfo() {
  if (cachedHardwareInfo && cachedHardwareInfo.deviceId) {
    return cachedHardwareInfo;
  }

  const [cpu, memory, storage, platform] = await Promise.all([
    chrome.system?.cpu?.getInfo
      ? callChromeApi((cb) => chrome.system.cpu.getInfo(cb))
      : Promise.resolve(null),
    chrome.system?.memory?.getInfo
      ? callChromeApi((cb) => chrome.system.memory.getInfo(cb))
      : Promise.resolve(null),
    chrome.system?.storage?.getInfo
      ? callChromeApi((cb) => chrome.system.storage.getInfo(cb))
      : Promise.resolve(null),
    chrome.runtime?.getPlatformInfo
      ? callChromeApi((cb) => chrome.runtime.getPlatformInfo(cb))
      : Promise.resolve(null),
  ]);

  const hw = await self.TaxCapLicense.computeHardwareFingerprint({
    cpu: cpu || {},
    memory: memory || {},
    storage: Array.isArray(storage) ? storage : [],
    os: platform?.os || (typeof navigator !== "undefined" ? navigator.platform : ""),
  });

  if (hw?.profile?.hasHardwareSignal && hw.deviceId) {
    cachedHardwareInfo = {
      deviceId: hw.deviceId,
      deviceLabel: hw.deviceLabel,
    };
    await chrome.storage.local
      .set({
        [DEVICE_ID_KEY]: cachedHardwareInfo.deviceId,
        [DEVICE_LABEL_KEY]: cachedHardwareInfo.deviceLabel,
      })
      .catch(() => {});
    return cachedHardwareInfo;
  }

  const res = await chrome.storage.local.get([DEVICE_ID_KEY, DEVICE_LABEL_KEY]);
  if (res[DEVICE_ID_KEY]) {
    cachedHardwareInfo = {
      deviceId: String(res[DEVICE_ID_KEY]),
      deviceLabel: String(res[DEVICE_LABEL_KEY] || hw.deviceLabel || "Thiết bị"),
    };
    return cachedHardwareInfo;
  }

  const rawUuid =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID().replace(/-/g, "")
      : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  cachedHardwareInfo = {
    deviceId: `dev_${rawUuid.slice(0, 12)}`,
    deviceLabel: hw.deviceLabel || "Thiết bị",
  };
  await chrome.storage.local
    .set({
      [DEVICE_ID_KEY]: cachedHardwareInfo.deviceId,
      [DEVICE_LABEL_KEY]: cachedHardwareInfo.deviceLabel,
    })
    .catch(() => {});
  return cachedHardwareInfo;
}

async function loadLicenseState() {
  const res = await chrome.storage.local.get([LICENSE_KEY, LAST_SEEN_MS_KEY]);
  const lockedUrl = getHardcodedApiUrl();
  const normalized = self.TaxCapLicense.normalizeLicenseState(res[LICENSE_KEY], lockedUrl);
  const storedLastSeen = Math.max(0, Number(res[LAST_SEEN_MS_KEY]) || 0);
  if (storedLastSeen > normalized.lastSeenMs) {
    normalized.lastSeenMs = storedLastSeen;
  }
  return normalized;
}

async function saveLicenseState(nextState) {
  const nowMs = Date.now();
  const highWater = Math.max(
    Number(nextState?.lastSeenMs) || 0,
    Number(nextState?.lastServerNowMs) || 0,
    nowMs,
  );
  const merged = {
    ...nextState,
    licenseApiUrl: resolveApiUrl("", nextState?.licenseApiUrl || ""),
    lastSeenMs: highWater,
  };
  await chrome.storage.local.set({
    [LICENSE_KEY]: merged,
    [LAST_SEEN_MS_KEY]: highWater,
  });
  return merged;
}

async function postAppsScript(apiUrl, payload) {
  const cleanUrl = resolveApiUrl(apiUrl, "");
  if (!self.TaxCapLicense.isValidAppsScriptUrl(cleanUrl)) {
    return {
      ok: false,
      reason: "NO_API_URL",
      message:
        "URL Google Apps Script chưa đúng định dạng https://script.google.com/macros/s/.../exec",
    };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort("timeout"), 12000);
  try {
    const res = await fetch(cleanUrl, {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    const text = await res.text();
    let data = null;
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
    if (!data || typeof data !== "object") {
      return {
        ok: false,
        networkError: true,
        message: "Google Apps Script trả về dữ liệu không hợp lệ (kiểm tra quyền Deploy: Anyone).",
      };
    }
    return data;
  } catch {
    return {
      ok: false,
      networkError: true,
      message: "Không kết nối được Google Sheets (kiểm tra Internet hoặc URL Apps Script).",
    };
  } finally {
    clearTimeout(timer);
  }
}

async function refreshLicenseIfNeeded(options = {}) {
  const force = Boolean(options.force);
  const current = await loadLicenseState();
  const licenseKey = self.TaxCapLicense.normalizeLicenseKey(options.licenseKey || current.licenseKey);
  const licenseApiUrl = resolveApiUrl(options.licenseApiUrl || "", current.licenseApiUrl);
  const localEval = self.TaxCapLicense.evaluateLocalLicense(current);

  if (!force && !localEval.needsRefresh) {
    return { state: current, evaluation: localEval };
  }
  if (!licenseKey || !licenseApiUrl) {
    const updated =
      !licenseApiUrl && licenseKey
        ? { ...current, licenseKey, lastError: "Chưa nhập URL Google Apps Script." }
        : current;
    return { state: updated, evaluation: self.TaxCapLicense.evaluateLocalLicense(updated) };
  }

  if (inFlightLicenseSync && !force) {
    return inFlightLicenseSync;
  }

  const run = (async () => {
    const { deviceId, deviceLabel } = await ensureDeviceInfo();
    const isSameKey = current.licenseKey === licenseKey;
    const sentCaptchaDelta = isSameKey ? Math.max(0, Number(current.pendingCaptchaDelta) || 0) : 0;
    const sentDelta = isSameKey
      ? Math.max(Number(current.pendingUsageDelta) || 0, sentCaptchaDelta)
      : 0;

    const payload = self.TaxCapCaptchaHelpers.buildLicenseSyncPayload({
      action: "verify",
      licenseKey,
      deviceId,
      deviceLabel,
      delta: sentDelta,
      captchaDelta: sentCaptchaDelta,
    });

    const serverRes = await postAppsScript(licenseApiUrl, payload);
    const nextState = self.TaxCapLicense.applyServerVerifyResult(current, serverRes, {
      licenseKey,
      licenseApiUrl,
      hardcodedApiUrl: getHardcodedApiUrl(),
      deviceId,
      sentDelta,
      sentCaptchaDelta,
      sentHddtDelta: 0,
      sentHosoDelta: 0,
      nowMs: Date.now(),
    });
    const savedState = await saveLicenseState(nextState);
    const nextEval = self.TaxCapLicense.evaluateLocalLicense(savedState);
    await updateBadge(false);
    return { state: savedState, evaluation: nextEval, serverRes };
  })();

  inFlightLicenseSync = run;
  try {
    return await run;
  } finally {
    if (inFlightLicenseSync === run) inFlightLicenseSync = null;
  }
}

async function ensureLicenseUnlocked() {
  const current = await loadLicenseState();
  const localEval = self.TaxCapLicense.evaluateLocalLicense(current);
  if (localEval.unlocked && !localEval.needsRefresh) {
    return { ok: true, state: current, evaluation: localEval };
  }
  if (!current.licenseKey) {
    return {
      ok: false,
      state: current,
      evaluation: localEval,
      message: "Chưa kích hoạt mã — bấm biểu tượng TaxCap Captcha để nhập mã.",
    };
  }
  const refreshed = await refreshLicenseIfNeeded({ force: Boolean(localEval.clockTampered) });
  if (refreshed.evaluation.unlocked) {
    return { ok: true, state: refreshed.state, evaluation: refreshed.evaluation };
  }
  return {
    ok: false,
    state: refreshed.state,
    evaluation: refreshed.evaluation,
    message: refreshed.evaluation.message || "Mã kích hoạt không hợp lệ.",
  };
}

async function recordCaptchaUsage(amount = 1) {
  const current = await loadLicenseState();
  if (!current.licenseKey || !current.lastVerifyOk) return;
  const next = self.TaxCapLicense.incrementPendingUsage(current, amount, Date.now(), "captcha");
  await saveLicenseState(next);
  if (next.pendingUsageDelta >= self.TaxCapLicense.USAGE_SYNC_BATCH_SIZE) {
    refreshLicenseIfNeeded({ force: true }).catch(() => {});
  }
}

async function updateBadge(hasError = false) {
  const lic = await loadLicenseState().catch(() => null);
  const licEval = lic ? self.TaxCapLicense.evaluateLocalLicense(lic) : { unlocked: false };
  if (!licEval.unlocked) {
    await chrome.action.setBadgeText({ text: "KEY" }).catch(() => {});
    await chrome.action.setBadgeBackgroundColor({ color: "#b45309" }).catch(() => {});
    return;
  }
  const settings = await getSettings();
  const isPaused = !settings.enabled || Date.now() < (settings.pausedUntil || 0);
  if (hasError) {
    await chrome.action.setBadgeText({ text: "!" }).catch(() => {});
    await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" }).catch(() => {});
    return;
  }
  if (isPaused) {
    await chrome.action.setBadgeText({ text: "||" }).catch(() => {});
    await chrome.action.setBadgeBackgroundColor({ color: "#64748b" }).catch(() => {});
    return;
  }
  await chrome.action.setBadgeText({ text: "" }).catch(() => {});
}

async function bumpStats(ok) {
  const today = new Date().toISOString().slice(0, 10);
  const res = await chrome.storage.local.get(STATS_KEY);
  const prev =
    res[STATS_KEY] && res[STATS_KEY].date === today
      ? res[STATS_KEY]
      : { date: today, solved: 0, failed: 0 };
  if (ok) prev.solved += 1;
  else prev.failed += 1;
  await chrome.storage.local.set({ [STATS_KEY]: prev });
}

/**
 * Xử lý yêu cầu giải ảnh captcha từ 46 cổng qua Offscreen Document ONNX cục bộ.
 */
async function handleSolveOnnx(msg) {
  const started = Date.now();
  const portal = self.TaxCapDirect.normalizePortalId(msg?.portal || msg?.cong || "hddt");
  const cong = String(msg?.cong || portal);

  const gate = await ensureLicenseUnlocked();
  if (!gate.ok) {
    return {
      ok: false,
      licenseLocked: true,
      message: gate.message,
    };
  }

  const rgba = msg?.rgba;
  const w = Number(msg?.w) || 0;
  const h = Number(msg?.h) || 0;
  if (!Array.isArray(rgba) || w <= 0 || h <= 0 || rgba.length !== w * h * 4) {
    await bumpStats(false);
    return { ok: false, message: "Không đọc được ảnh captcha" };
  }

  try {
    await ensureOffscreenDocument();
  } catch {
    await bumpStats(false);
    await updateBadge(true);
    return { ok: false, message: "Không khởi tạo được bộ giải ONNX cục bộ" };
  }

  const offRes = await sendToOffscreen({
    loai: "offscreen_giai",
    cong,
    rgba,
    w,
    h,
  });

  const latencyMs = Math.max(1, Date.now() - started);
  const captcha = self.TaxCapDirect.sanitizeCaptchaText(String(offRes?.ma || ""));

  if (!offRes?.ok || !captcha) {
    await bumpStats(false);
    await updateBadge(false);
    return {
      ok: false,
      message: offRes?.message || "Không đọc được, bấm thử lại",
      latencyMs,
    };
  }

  await recordCaptchaUsage(1);
  await bumpStats(true);
  await updateBadge(false);

  return {
    ok: true,
    captcha,
    source: "onnx-local",
    latencyMs,
  };
}

chrome.runtime.onInstalled.addListener(async () => {
  const res = await chrome.storage.local.get(SETTINGS_KEY);
  const saved = res[SETTINGS_KEY];
  if (!saved) {
    await chrome.storage.local.set({ [SETTINGS_KEY]: self.TAXCAP_DEFAULTS });
  } else {
    const resolvedUrl = resolveApiUrl("", saved.licenseApiUrl || "");
    const nextSettings = self.TaxCapCaptchaHelpers.mergeCaptchaSettings(
      self.TAXCAP_DEFAULTS,
      saved,
      resolvedUrl,
    );
    await chrome.storage.local.set({ [SETTINGS_KEY]: nextSettings });
  }
  // Dọn khóa lưu trữ cũ không còn dùng
  await chrome.storage.local
    .remove(["taxcapMemory", "taxcapSamples", "taxcapLogs", "taxcapActiveMainTab"])
    .catch(() => {});
  await ensureDeviceInfo().catch(() => {});
  await updateBadge(false);
});

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area !== "local" || !changes[SETTINGS_KEY]) return;
  const next = changes[SETTINGS_KEY].newValue;
  if (next?.pausedUntil > Date.now()) {
    chrome.alarms?.create(PAUSE_ALARM, { when: next.pausedUntil + 500 });
  }
  await updateBadge(false);
});

chrome.alarms?.onAlarm?.addListener((alarm) => {
  if (alarm.name === PAUSE_ALARM) updateBadge(false);
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg?.type) return;

  if (msg.type === "TAXCAP_GET_SETTINGS") {
    (async () => {
      const [settings, licState] = await Promise.all([getSettings(), loadLicenseState()]);
      let evaluation = self.TaxCapLicense.evaluateLocalLicense(licState);
      if (licState.licenseKey && (evaluation.needsRefresh || evaluation.clockTampered)) {
        const refreshed = await refreshLicenseIfNeeded({ force: Boolean(evaluation.clockTampered) });
        evaluation = refreshed.evaluation;
      }
      sendResponse({
        ...settings,
        licenseGate: {
          unlocked: evaluation.unlocked,
          reason: evaluation.reason,
          message: evaluation.message,
        },
      });
    })();
    return true;
  }

  if (msg.type === "TAXCAP_LICENSE_STATUS" || msg.type === "TAXCAP_GET_LICENSE") {
    (async () => {
      try {
        const [devInfo, licState] = await Promise.all([ensureDeviceInfo(), loadLicenseState()]);
        const evaluation = self.TaxCapLicense.evaluateLocalLicense(licState);
        const hardcodedApiUrl = getHardcodedApiUrl();
        sendResponse({
          ok: true,
          deviceId: devInfo.deviceId,
          deviceLabel: devInfo.deviceLabel,
          license: licState,
          state: licState,
          evaluation,
          defaultApiUrl: hardcodedApiUrl,
          apiUrlLocked: Boolean(hardcodedApiUrl),
        });
      } catch (err) {
        sendResponse({
          ok: false,
          message: err?.message || "Lỗi đọc trạng thái bản quyền.",
        });
      }
    })();
    return true;
  }

  if (msg.type === "TAXCAP_LICENSE_ACTIVATE" || msg.type === "TAXCAP_ACTIVATE_LICENSE") {
    refreshLicenseIfNeeded({
      force: true,
      licenseKey: msg.licenseKey || "",
      licenseApiUrl: msg.licenseApiUrl || "",
    })
      .then(async (res) => {
        const devInfo = await ensureDeviceInfo();
        const hardcodedApiUrl = getHardcodedApiUrl();
        sendResponse({
          ok: res.evaluation.unlocked,
          deviceId: devInfo.deviceId,
          deviceLabel: devInfo.deviceLabel,
          license: res.state,
          state: res.state,
          evaluation: res.evaluation,
          defaultApiUrl: hardcodedApiUrl,
          apiUrlLocked: Boolean(hardcodedApiUrl),
          message: res.evaluation.unlocked ? "Kích hoạt thành công!" : res.evaluation.message,
        });
      })
      .catch(() => sendResponse({ ok: false, message: "Lỗi kích hoạt mã." }));
    return true;
  }

  if (msg.type === "TAXCAP_LICENSE_REFRESH") {
    refreshLicenseIfNeeded({ force: true })
      .then(async (res) => {
        const devInfo = await ensureDeviceInfo();
        const hardcodedApiUrl = getHardcodedApiUrl();
        sendResponse({
          ok: res.evaluation.unlocked,
          deviceId: devInfo.deviceId,
          deviceLabel: devInfo.deviceLabel,
          license: res.state,
          evaluation: res.evaluation,
          defaultApiUrl: hardcodedApiUrl,
          apiUrlLocked: Boolean(hardcodedApiUrl),
          message: res.evaluation.unlocked ? "Đã đồng bộ Google Sheets." : res.evaluation.message,
        });
      })
      .catch(() => sendResponse({ ok: false, message: "Không đồng bộ được." }));
    return true;
  }

  if (msg.type === "TAXCAP_LICENSE_DEACTIVATE") {
    // Đăng xuất key trên trình duyệt: chỉ đồng bộ nốt lượt dùng đang chờ, KHÔNG gỡ deviceId khỏi Google Sheet
    (async () => {
      const [current, devInfo] = await Promise.all([loadLicenseState(), ensureDeviceInfo()]);
      const effectiveUrl = resolveApiUrl("", current.licenseApiUrl);
      if (current.licenseKey && effectiveUrl) {
        const payload = self.TaxCapCaptchaHelpers.buildLicenseSyncPayload({
          action: "deactivate",
          licenseKey: current.licenseKey,
          deviceId: devInfo.deviceId,
          deviceLabel: devInfo.deviceLabel,
          delta: Math.max(0, Number(current.pendingUsageDelta) || 0),
          captchaDelta: Math.max(0, Number(current.pendingCaptchaDelta) || 0),
        });
        await postAppsScript(effectiveUrl, payload).catch(() => {});
      }
      const hardcodedApiUrl = getHardcodedApiUrl();
      const resetState = self.TaxCapLicense.createEmptyLicenseState(
        hardcodedApiUrl || effectiveUrl,
        Math.max(current.lastSeenMs || 0, Date.now()),
      );
      const saved = await saveLicenseState(resetState);
      await updateBadge(false);
      sendResponse({
        ok: true,
        deviceId: devInfo.deviceId,
        deviceLabel: devInfo.deviceLabel,
        license: saved,
        evaluation: self.TaxCapLicense.evaluateLocalLicense(saved),
        defaultApiUrl: hardcodedApiUrl,
        apiUrlLocked: Boolean(hardcodedApiUrl),
      });
    })();
    return true;
  }

  if (msg.type === "TAXCAP_SOLVE_ONNX") {
    handleSolveOnnx(msg).then(sendResponse);
    return true;
  }

  if (msg.type === "TAXCAP_RECORD_LOCAL") {
    (async () => {
      const gate = await ensureLicenseUnlocked();
      if (!gate.ok) {
        sendResponse({ ok: false, licenseLocked: true, message: gate.message });
        return;
      }
      await recordCaptchaUsage(1);
      await bumpStats(true);
      await updateBadge(false);
      sendResponse({ ok: true, localOnly: true });
    })();
    return true;
  }

  if (msg.type === "TAXCAP_PING") {
    (async () => {
      try {
        await ensureOffscreenDocument();
        const rawRes = await sendToOffscreen({ loai: "offscreen_ping" });
        const normalized = self.TaxCapCaptchaHelpers.normalizeOffscreenPingResponse(rawRes);
        await updateBadge(!normalized.ok);
        sendResponse(normalized);
      } catch (err) {
        await updateBadge(true);
        sendResponse(
          self.TaxCapCaptchaHelpers.normalizeOffscreenPingResponse({
            ok: false,
            message: err?.message || "Không mở được Offscreen Document ONNX.",
          }),
        );
      }
    })();
    return true;
  }

  if (msg.type === "TAXCAP_CHECK_LICENSE") {
    ensureLicenseUnlocked()
      .then((res) => {
        sendResponse({
          ok: Boolean(res.ok),
          locked: !res.ok,
          reason: res.evaluation?.reason || "",
          message: res.message || res.evaluation?.message || "",
        });
      })
      .catch(() => {
        sendResponse({
          ok: false,
          locked: true,
          reason: "ERROR",
          message: "Không kiểm tra được trạng thái kích hoạt.",
        });
      });
    return true;
  }
});
