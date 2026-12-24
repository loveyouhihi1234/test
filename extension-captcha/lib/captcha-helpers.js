// Các hàm thuần xử lý dữ liệu cho TaxCap Captcha Service Worker.
// Tách riêng để vừa chạy trực tiếp trong Chrome Service Worker (self.TaxCapCaptchaHelpers)
// vừa có thể kiểm thử đơn vị độc lập bằng node:test.
((root) => {
  /**
   * Chuẩn hóa phản hồi từ lệnh `offscreen_ping` gửi từ offscreen.js về background.js.
   * Vá lỗi lệch tên trường cũ (`charsetSize`/`message` bên offscreen vs `soKyTu`/`loi` bên background).
   *
   * @param {object|null|undefined} res Phản hồi thô từ offscreen document
   * @returns {object} Phản hồi chuẩn cho giao diện Side Panel
   */
  function normalizeOffscreenPingResponse(res) {
    if (res && res.ok === true) {
      const rawCount = res.charsetSize ?? res.soKyTu ?? 0;
      const charsetCount = Math.max(0, Number(rawCount) || 0);
      const loadMs = Math.max(0, Number(res.ms_nap ?? res.loadMs) || 0);
      return {
        ok: true,
        mode: "local-onnx",
        model: "ddddocr_old.onnx",
        charsetCount,
        loadMs,
      };
    }

    const message =
      String(res?.message || res?.loi || "").trim() ||
      "Không nạp được mô hình ONNX cục bộ.";

    return {
      ok: false,
      mode: "local-onnx",
      model: "ddddocr_old.onnx",
      charsetCount: 0,
      message,
    };
  }

  /**
   * Chuẩn hóa đối tượng lỗi khi giao tiếp với Offscreen Document gặp sự cố.
   * Trả về cả `message` và `loi` để tương thích tuyệt đối với mọi luồng gọi.
   *
   * @param {unknown} rawMessage Thông điệp lỗi gốc
   * @param {string} fallback Thông điệp mặc định
   */
  function normalizeOffscreenCommError(rawMessage, fallback = "Lỗi liên lạc Offscreen ONNX") {
    const clean = String(rawMessage || "").trim() || fallback;
    return {
      ok: false,
      message: clean,
      loi: clean,
    };
  }

  /**
   * Gộp cài đặt lưu trong chrome.storage.local với cấu hình mặc định.
   * Luôn ép `solverMode` về `"local-onnx"` để đảm bảo không bao giờ gửi ảnh ra ngoài.
   *
   * @param {object} defaults Cấu hình mặc định từ config.js
   * @param {object|null|undefined} saved Cấu hình người dùng đã lưu
   * @param {string} resolvedApiUrl URL Apps Script đã được chuẩn hóa/khóa cứng
   */
  function mergeCaptchaSettings(defaults, saved, resolvedApiUrl = "") {
    const base = defaults && typeof defaults === "object" ? defaults : {};
    const stored = saved && typeof saved === "object" ? saved : {};
    return {
      ...base,
      ...stored,
      enabled: stored.enabled !== false,
      pausedUntil: Math.max(0, Number(stored.pausedUntil) || 0),
      licenseApiUrl: String(resolvedApiUrl || base.licenseApiUrl || "").trim(),
      solverMode: "local-onnx",
      portals: {
        ...(base.portals || {}),
        ...(stored.portals || {}),
      },
    };
  }

  /**
   * Tạo payload gửi tới Google Apps Script cho hành động `verify` hoặc `deactivate`.
   * Extension TaxCap Captcha chỉ ghi nhận `captchaDelta` (giữ `hddtDelta: 0, hosoDelta: 0`
   * để tương thích 100% schema Google Sheets hiện có dùng chung với TaxCap Desktop).
   *
   * @param {object} params Tham số phiên đồng bộ
   */
  function buildLicenseSyncPayload(params) {
    const action = params?.action === "deactivate" ? "deactivate" : "verify";
    const captchaDelta = Math.max(0, Number(params?.captchaDelta) || 0);
    const totalDelta = Math.max(captchaDelta, Number(params?.delta) || 0);
    return {
      action,
      licenseKey: String(params?.licenseKey || "").trim(),
      deviceId: String(params?.deviceId || "").trim(),
      deviceLabel: String(params?.deviceLabel || "").trim(),
      delta: totalDelta,
      captchaDelta,
      hddtDelta: 0,
      hosoDelta: 0,
    };
  }

  const api = {
    normalizeOffscreenPingResponse,
    normalizeOffscreenCommError,
    mergeCaptchaSettings,
    buildLicenseSyncPayload,
  };

  if (typeof root !== "undefined") {
    root.TaxCapCaptchaHelpers = api;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof self !== "undefined" ? self : typeof globalThis !== "undefined" ? globalThis : this);
