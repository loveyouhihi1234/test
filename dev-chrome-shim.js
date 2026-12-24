// Lightweight Chrome Extension API shim for web preview (ignored inside real Chrome Extensions).
(() => {
  if (typeof window === "undefined") return;
  if (typeof window.chrome !== "undefined" && window.chrome.runtime && window.chrome.runtime.id) {
    return;
  }

  const STORAGE_PREFIX = "taxcap_preview_storage:";
  const LICENSE_KEY = "taxcapLicense";
  const SETTINGS_KEY = "taxcapSettings";
  const DEVICE_ID_KEY = "taxcapDeviceId";
  const DEVICE_LABEL_KEY = "taxcapDeviceLabel";

  const storageListeners = new Set();

  function isAutostartPreview() {
    try {
      const topSearch = window.top ? window.top.location.search : window.location.search;
      const params = new URLSearchParams(topSearch || window.location.search);
      return params.get("autostart") === "1";
    } catch {
      const params = new URLSearchParams(window.location.search);
      return params.get("autostart") === "1";
    }
  }

  function readKey(key) {
    try {
      const raw = window.localStorage.getItem(STORAGE_PREFIX + key);
      return raw === null ? undefined : JSON.parse(raw);
    } catch {
      return undefined;
    }
  }

  function writeKey(key, value) {
    try {
      window.localStorage.setItem(STORAGE_PREFIX + key, JSON.stringify(value));
    } catch {
      // Ignore storage quota / private mode errors
    }
  }

  function removeKey(key) {
    try {
      window.localStorage.removeItem(STORAGE_PREFIX + key);
    } catch {
      // Ignore
    }
  }

  function notifyStorageListeners(changes) {
    if (!changes || Object.keys(changes).length === 0) return;
    for (const fn of storageListeners) {
      try {
        fn(changes, "local");
      } catch {
        // Ignore listener errors
      }
    }
  }

  window.addEventListener("storage", (e) => {
    if (!e.key || !e.key.startsWith(STORAGE_PREFIX)) return;
    const key = e.key.slice(STORAGE_PREFIX.length);
    let oldValue;
    let newValue;
    try {
      oldValue = e.oldValue === null ? undefined : JSON.parse(e.oldValue);
    } catch {
      oldValue = undefined;
    }
    try {
      newValue = e.newValue === null ? undefined : JSON.parse(e.newValue);
    } catch {
      newValue = undefined;
    }
    notifyStorageListeners({ [key]: { oldValue, newValue } });
  });

  function getDeviceInfo() {
    let deviceId = readKey(DEVICE_ID_KEY);
    if (!deviceId) {
      const rand =
        typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
          ? crypto.randomUUID().replace(/-/g, "").slice(0, 12)
          : Math.random().toString(36).slice(2, 14);
      deviceId = `dev_${rand}`;
      writeKey(DEVICE_ID_KEY, deviceId);
    }
    const deviceLabel = readKey(DEVICE_LABEL_KEY) || "Web Preview";
    return { deviceId, deviceLabel };
  }

  function getHardcodedApiUrl() {
    const raw = self.TAXCAP_DEFAULTS?.licenseApiUrl || "";
    if (self.TaxCapLicense?.normalizeLicenseApiUrl) {
      return self.TaxCapLicense.normalizeLicenseApiUrl(raw);
    }
    return String(raw).trim().replace(/\/+$/, "");
  }

  function buildAutostartLicense(nowMs) {
    const hardcodedUrl = getHardcodedApiUrl();
    const base = self.TaxCapLicense?.createEmptyLicenseState
      ? self.TaxCapLicense.createEmptyLicenseState(hardcodedUrl, nowMs)
      : {};
    const today = self.TaxCapLicense?.getTodayDateKey
      ? self.TaxCapLicense.getTodayDateKey(nowMs)
      : new Date(nowMs).toISOString().slice(0, 10);
    return {
      ...base,
      licenseKey: "TC-PREVIEW-DEMO",
      licenseApiUrl: hardcodedUrl,
      userName: "Chế độ xem trước",
      status: "ACTIVE",
      expiresAt: "FOREVER",
      maxDevices: 1,
      deviceCount: 1,
      maxMst: 0,
      mstList: [],
      dailyLimit: 0,
      baseUsedToday: 0,
      usedDate: today,
      verifiedAt: nowMs,
      cacheExpiresAt: nowMs + 15 * 60 * 1000,
      lastSeenMs: nowMs,
      lastServerNowMs: nowMs,
      lastVerifyOk: true,
      lastReason: "ACTIVE",
      lastError: "",
    };
  }

  function readLicenseResponse() {
    const { deviceId, deviceLabel } = getDeviceInfo();
    const hardcodedUrl = getHardcodedApiUrl();
    const stored = readKey(LICENSE_KEY);
    const usePreview = !stored && isAutostartPreview();
    const rawLic = usePreview ? buildAutostartLicense(Date.now()) : stored || null;
    const licState = self.TaxCapLicense?.normalizeLicenseState
      ? self.TaxCapLicense.normalizeLicenseState(rawLic, hardcodedUrl)
      : rawLic || {};
    const evaluation = self.TaxCapLicense?.evaluateLocalLicense
      ? self.TaxCapLicense.evaluateLocalLicense(licState)
      : { unlocked: false, reason: "UNACTIVATED", message: "" };
    return {
      ok: true,
      deviceId,
      deviceLabel,
      license: licState,
      state: licState,
      evaluation,
      defaultApiUrl: hardcodedUrl,
      apiUrlLocked: Boolean(hardcodedUrl),
    };
  }

  async function handleRuntimeMessage(msg) {
    if (!msg || typeof msg !== "object") return { ok: false };

    if (msg.type === "TAXCAP_GET_SETTINGS") {
      const defaults = self.TAXCAP_DEFAULTS || {
        solverMode: "local-onnx",
        enabled: true,
        pausedUntil: 0,
        portals: {},
      };
      const saved = readKey(SETTINGS_KEY) || {};
      return {
        ...defaults,
        ...saved,
        portals: { ...(defaults.portals || {}), ...(saved.portals || {}) },
      };
    }

    if (msg.type === "TAXCAP_LICENSE_STATUS") {
      return readLicenseResponse();
    }

    if (msg.type === "TAXCAP_LICENSE_DEACTIVATE") {
      const hardcodedUrl = getHardcodedApiUrl();
      const empty = self.TaxCapLicense?.createEmptyLicenseState
        ? self.TaxCapLicense.createEmptyLicenseState(hardcodedUrl)
        : { status: "UNACTIVATED", licenseKey: "" };
      await storageLocal.set({ [LICENSE_KEY]: empty });
      return readLicenseResponse();
    }

    if (msg.type === "TAXCAP_LICENSE_REFRESH") {
      const status = readLicenseResponse();
      return {
        ...status,
        ok: Boolean(status.evaluation?.unlocked),
        message: status.evaluation?.unlocked
          ? "Đã cập nhật trạng thái bản quyền."
          : status.evaluation?.message || "Chưa kích hoạt mã bản quyền.",
      };
    }

    if (msg.type === "TAXCAP_LICENSE_ACTIVATE") {
      const { deviceId, deviceLabel } = getDeviceInfo();
      const hardcodedUrl = getHardcodedApiUrl();
      const cleanUrl = self.TaxCapLicense.resolveEffectiveApiUrl(
        msg.licenseApiUrl || "",
        "",
        hardcodedUrl,
      );
      const cleanKey = self.TaxCapLicense.normalizeLicenseKey(msg.licenseKey || "");
      const current = self.TaxCapLicense.normalizeLicenseState(
        readKey(LICENSE_KEY) || null,
        hardcodedUrl,
      );

      if (!self.TaxCapLicense.isValidAppsScriptUrl(cleanUrl)) {
        return {
          ok: false,
          deviceId,
          deviceLabel,
          license: current,
          evaluation: self.TaxCapLicense.evaluateLocalLicense(current),
          defaultApiUrl: hardcodedUrl,
          apiUrlLocked: Boolean(hardcodedUrl),
          message:
            "URL Google Apps Script chưa đúng định dạng https://script.google.com/macros/s/.../exec",
        };
      }

      let serverRes;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort("timeout"), 12000);
      try {
        const resp = await fetch(cleanUrl, {
          method: "POST",
          headers: { "Content-Type": "text/plain;charset=utf-8" },
          body: JSON.stringify({
            action: "verify",
            licenseKey: cleanKey,
            deviceId,
            deviceLabel,
            delta: 0,
          }),
          signal: controller.signal,
        });
        const text = await resp.text();
        try {
          serverRes = JSON.parse(text);
        } catch {
          serverRes = null;
        }
        if (!serverRes || typeof serverRes !== "object") {
          serverRes = {
            ok: false,
            networkError: true,
            message:
              "Google Apps Script trả về dữ liệu không hợp lệ (kiểm tra Deploy Web App: Anyone).",
          };
        }
      } catch {
        serverRes = {
          ok: false,
          networkError: true,
          message: "Không kết nối được Google Sheets (kiểm tra Internet hoặc URL Apps Script).",
        };
      } finally {
        clearTimeout(timer);
      }

      const nextState = self.TaxCapLicense.applyServerVerifyResult(current, serverRes, {
        licenseKey: cleanKey,
        licenseApiUrl: cleanUrl,
        hardcodedApiUrl: hardcodedUrl,
        deviceId,
        sentDelta: 0,
        nowMs: Date.now(),
      });
      await storageLocal.set({ [LICENSE_KEY]: nextState });
      const evaluation = self.TaxCapLicense.evaluateLocalLicense(nextState);
      return {
        ok: evaluation.unlocked,
        deviceId,
        deviceLabel,
        license: nextState,
        state: nextState,
        evaluation,
        defaultApiUrl: hardcodedUrl,
        apiUrlLocked: Boolean(hardcodedUrl),
        message: evaluation.unlocked
          ? "Kích hoạt thành công!"
          : evaluation.message || nextState.lastError,
      };
    }

    if (msg.type === "TAXCAP_PING") {
      try {
        const basePrefix = window.location.pathname.startsWith("/extension-captcha/")
          ? "/extension-captcha"
          : "";
        const [charsetRes, modelRes] = await Promise.all([
          fetch(`${basePrefix}/thu_vien/charset.json`),
          fetch(`${basePrefix}/thu_vien/ddddocr_old.onnx`, { method: "HEAD" }),
        ]);
        const charset = charsetRes.ok ? await charsetRes.json() : [];
        if (!modelRes.ok) {
          return {
            ok: false,
            message: "Không tìm thấy tệp thu_vien/ddddocr_old.onnx trong thư mục tiện ích.",
          };
        }
        return {
          ok: true,
          model: "ddddocr_old.onnx",
          charsetCount: Array.isArray(charset) ? charset.length : 0,
        };
      } catch {
        return {
          ok: false,
          message: "Chế độ xem trước web không chạy Offscreen ONNX Service Worker.",
        };
      }
    }

    return { ok: false };
  }

  const storageLocal = {
    async get(keys) {
      const result = {};
      if (keys === null || keys === undefined) {
        for (let i = 0; i < window.localStorage.length; i += 1) {
          const fullKey = window.localStorage.key(i);
          if (fullKey && fullKey.startsWith(STORAGE_PREFIX)) {
            const k = fullKey.slice(STORAGE_PREFIX.length);
            result[k] = readKey(k);
          }
        }
        return result;
      }
      if (typeof keys === "string") {
        const val = readKey(keys);
        if (val !== undefined) result[keys] = val;
        return result;
      }
      if (Array.isArray(keys)) {
        for (const k of keys) {
          const val = readKey(k);
          if (val !== undefined) result[k] = val;
        }
        return result;
      }
      if (typeof keys === "object") {
        for (const [k, defVal] of Object.entries(keys)) {
          const val = readKey(k);
          result[k] = val !== undefined ? val : defVal;
        }
      }
      return result;
    },
    async set(items) {
      const changes = {};
      for (const [k, v] of Object.entries(items || {})) {
        const oldValue = readKey(k);
        writeKey(k, v);
        changes[k] = { oldValue, newValue: v };
      }
      notifyStorageListeners(changes);
    },
    async remove(keys) {
      const list = Array.isArray(keys) ? keys : [keys];
      const changes = {};
      for (const k of list) {
        const oldValue = readKey(k);
        removeKey(k);
        changes[k] = { oldValue, newValue: undefined };
      }
      notifyStorageListeners(changes);
    },
    async clear() {
      const keysToRemove = [];
      for (let i = 0; i < window.localStorage.length; i += 1) {
        const fullKey = window.localStorage.key(i);
        if (fullKey && fullKey.startsWith(STORAGE_PREFIX)) {
          keysToRemove.push(fullKey.slice(STORAGE_PREFIX.length));
        }
      }
      await storageLocal.remove(keysToRemove);
    },
  };

  function createEventEmitter() {
    const listeners = new Set();
    return {
      addListener(fn) {
        if (typeof fn === "function") listeners.add(fn);
      },
      removeListener(fn) {
        listeners.delete(fn);
      },
      hasListener(fn) {
        return listeners.has(fn);
      },
    };
  }

  window.chrome = {
    runtime: {
      lastError: null,
      getURL(p) {
        return "/" + String(p || "").replace(/^\/+/, "");
      },
      sendMessage(msg, callback) {
        const promise = handleRuntimeMessage(msg);
        if (typeof callback === "function") {
          promise.then((res) => callback(res)).catch(() => callback({ ok: false }));
          return undefined;
        }
        return promise;
      },
      onMessage: createEventEmitter(),
    },
    storage: {
      local: storageLocal,
      onChanged: {
        addListener(fn) {
          if (typeof fn === "function") storageListeners.add(fn);
        },
        removeListener(fn) {
          storageListeners.delete(fn);
        },
      },
    },
    tabs: {
      async query() {
        return [];
      },
      async sendMessage() {
        throw new Error("Cần mở tiện ích trên Chrome cùng trang cổng thuế để kết nối tab.");
      },
      connect() {
        return {
          postMessage() {},
          disconnect() {},
          onMessage: createEventEmitter(),
          onDisconnect: createEventEmitter(),
        };
      },
      onRemoved: createEventEmitter(),
      onUpdated: createEventEmitter(),
    },
  };
})();
