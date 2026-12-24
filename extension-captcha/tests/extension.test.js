// Bộ kiểm thử tự động cho Chặng 1: Extension TaxCap Captcha (extension-captcha/)
// Xác minh:
// 1. manifest.json chuẩn MV3, sạch quyền thừa (không downloads, không web_accessible_resources, không hddt/hoso)
// 2. Bao phủ đủ 46 cổng (4 cổng chính + 42 cổng mở rộng) và mọi tệp khai báo đều tồn tại
// 3. Không còn thư mục/tệp tàn dư của hddt, hoso, fonts, panels
// 4. Toàn bộ tệp JS vượt qua kiểm tra cú pháp (node --check)
// 5. Hàm chuẩn hóa offscreen_ping vá triệt để lỗi charsetSize/soKyTu và message/loi
// 6. Thuật toán sinh HWID trong license.js ổn định, trả đúng định dạng hw_<12hex>

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { execFileSync } = require("node:child_process");

const EXT_ROOT = path.resolve(__dirname, "..");
const helpers = require("../lib/captcha-helpers.js");

function listJsFiles(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "ort" || entry.name === "tests") continue;
      listJsFiles(full, out);
    } else if (entry.name.endsWith(".js")) {
      out.push(full);
    }
  }
  return out;
}

test("manifest.json hợp lệ, sạch quyền downloads/hddt/hoso và trỏ thẳng sidepanel.html", () => {
  const manifestPath = path.join(EXT_ROOT, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));

  assert.equal(manifest.manifest_version, 3);
  assert.equal(manifest.short_name, "TaxCap Captcha");
  assert.equal(manifest.side_panel?.default_path, "sidepanel.html");
  assert.equal(manifest.background?.service_worker, "background.js");

  // Không còn quyền downloads và không còn web_accessible_resources
  assert.equal(manifest.permissions.includes("downloads"), false);
  assert.equal("web_accessible_resources" in manifest, false);

  // Giữ đầy đủ quyền tối thiểu cho giải Captcha + HWID + Side Panel
  for (const requiredPerm of [
    "storage",
    "alarms",
    "sidePanel",
    "offscreen",
    "system.cpu",
    "system.memory",
    "system.storage",
  ]) {
    assert.ok(manifest.permissions.includes(requiredPerm), `Thiếu quyền bắt buộc: ${requiredPerm}`);
  }

  // Kiểm tra content_scripts không chứa dấu vết tải HĐĐT / Hồ sơ
  const allScripts = manifest.content_scripts.flatMap((cs) => cs.js || []);
  for (const scriptRel of allScripts) {
    assert.doesNotMatch(scriptRel, /content\/(hddt|hoso|fonts)\//i);
    assert.doesNotMatch(scriptRel, /(hddt-api|hddt-content|gdt-api|hoso-content|report|xlsx|pdf|zip)\.js$/i);
    const fullPath = path.join(EXT_ROOT, scriptRel);
    assert.ok(fs.existsSync(fullPath), `Tệp content script không tồn tại: ${scriptRel}`);
  }

  // Kiểm tra các tệp icon, background, sidepanel đều tồn tại
  assert.ok(fs.existsSync(path.join(EXT_ROOT, manifest.side_panel.default_path)));
  assert.ok(fs.existsSync(path.join(EXT_ROOT, manifest.background.service_worker)));
  for (const iconRel of Object.values(manifest.icons || {})) {
    assert.ok(fs.existsSync(path.join(EXT_ROOT, iconRel)), `Thiếu icon: ${iconRel}`);
  }
});

test("Không còn bất kỳ thư mục/tệp tàn dư nào của hddt, hoso, fonts hoặc panels", () => {
  const forbiddenPaths = [
    "content/hddt",
    "content/hoso",
    "content/fonts",
    "panels",
    "icons/hddt-logo.svg",
    "icons/hoso-logo.svg",
  ];
  for (const rel of forbiddenPaths) {
    assert.equal(
      fs.existsSync(path.join(EXT_ROOT, rel)),
      false,
      `Phát hiện tệp/thư mục thừa chưa gỡ: ${rel}`,
    );
  }

  const bgCode = fs.readFileSync(path.join(EXT_ROOT, "background.js"), "utf8");
  assert.doesNotMatch(bgCode, /TAXCAP_DOWNLOAD_FILE|chrome\.downloads|TAXCAP_CHECK_MST/);
});

test("Bao phủ đầy đủ 46 cổng (4 cổng chính + 42 cổng mở rộng)", () => {
  const ctx = {};
  ctx.window = ctx;
  ctx.self = ctx;
  const catalogSrc = fs.readFileSync(path.join(EXT_ROOT, "content/cau_hinh_cong.js"), "utf8");
  vm.runInNewContext(catalogSrc, ctx);

  const allPortals = ctx.CONG_THUE;
  assert.ok(Array.isArray(allPortals), "CONG_THUE phải là mảng");
  assert.equal(allPortals.length, 46, `Kỳ vọng đúng 46 cổng, thực tế: ${allPortals.length}`);

  const mainPortals = allPortals.filter((p) => Boolean(p.portalId));
  const extPortals = allPortals.filter((p) => !p.portalId);
  assert.equal(mainPortals.length, 4);
  assert.equal(extPortals.length, 42);

  // Xác minh mọi hostname trong CONG_THUE đều khớp với content_scripts matches của manifest
  const manifest = JSON.parse(fs.readFileSync(path.join(EXT_ROOT, "manifest.json"), "utf8"));
  const allMatches = manifest.content_scripts.flatMap((cs) => cs.matches || []);
  for (const portal of allPortals) {
    const host = portal.hostname;
    const matched = allMatches.some((pattern) => {
      if (pattern.includes(`://${host}/`)) return true;
      const wildcard = pattern.match(/^https:\/\/\*\.([^/]+)\/\*$/);
      if (wildcard) {
        const base = wildcard[1];
        return host === base || host.endsWith(`.${base}`);
      }
      return false;
    });
    assert.ok(matched, `Hostname ${host} không được khai báo trong manifest content_scripts`);
  }
});

test("Toàn bộ tệp JavaScript trong extension-captcha hợp lệ về mặt cú pháp", () => {
  const jsFiles = listJsFiles(EXT_ROOT);
  assert.ok(jsFiles.length >= 15, "Thiếu các tệp JS của extension");
  for (const filePath of jsFiles) {
    execFileSync(process.execPath, ["--check", filePath], { stdio: "pipe" });
  }
});

test("normalizeOffscreenPingResponse vá triệt để lỗi lệch trường charsetSize/soKyTu và message/loi", () => {
  // Trường hợp offscreen.js trả về chuẩn mới: charsetSize + ms_nap
  const okNew = helpers.normalizeOffscreenPingResponse({
    ok: true,
    charsetSize: 8210,
    ms_nap: 142,
  });
  assert.deepEqual(okNew, {
    ok: true,
    mode: "local-onnx",
    model: "ddddocr_old.onnx",
    charsetCount: 8210,
    loadMs: 142,
  });

  // Trường hợp tương thích ngược: soKyTu
  const okLegacy = helpers.normalizeOffscreenPingResponse({
    ok: true,
    soKyTu: 512,
  });
  assert.equal(okLegacy.ok, true);
  assert.equal(okLegacy.charsetCount, 512);

  // Trường hợp lỗi offscreen trả về `message` (lỗi cũ bị mất do đọc res.loi)
  const errNew = helpers.normalizeOffscreenPingResponse({
    ok: false,
    message: "Không tìm thấy tệp thu_vien/ddddocr_old.onnx",
  });
  assert.equal(errNew.ok, false);
  assert.equal(errNew.message, "Không tìm thấy tệp thu_vien/ddddocr_old.onnx");

  // Trường hợp lỗi legacy `loi`
  const errLegacy = helpers.normalizeOffscreenPingResponse({
    ok: false,
    loi: "Lỗi WASM",
  });
  assert.equal(errLegacy.ok, false);
  assert.equal(errLegacy.message, "Lỗi WASM");
});

test("buildLicenseSyncPayload & mergeCaptchaSettings hoạt động chính xác cho bản Captcha-only", () => {
  const payload = helpers.buildLicenseSyncPayload({
    action: "verify",
    licenseKey: "TC-DEMO-1234",
    deviceId: "hw_abcdef123456",
    deviceLabel: "Win · Intel · 16GB",
    captchaDelta: 7,
    delta: 7,
  });
  assert.deepEqual(payload, {
    action: "verify",
    licenseKey: "TC-DEMO-1234",
    deviceId: "hw_abcdef123456",
    deviceLabel: "Win · Intel · 16GB",
    delta: 7,
    captchaDelta: 7,
    hddtDelta: 0,
    hosoDelta: 0,
  });

  const merged = helpers.mergeCaptchaSettings(
    {
      solverMode: "local-onnx",
      enabled: true,
      pausedUntil: 0,
      portals: { hddt: true, dvc: true },
    },
    { solverMode: "remote-hack", enabled: false, portals: { dvc: false } },
    "https://script.google.com/macros/s/test/exec",
  );
  assert.equal(merged.solverMode, "local-onnx");
  assert.equal(merged.enabled, false);
  assert.equal(merged.portals.hddt, true);
  assert.equal(merged.portals.dvc, false);
});

test("license.js sinh mã phần cứng HWID ổn định đúng định dạng hw_<12hex>", async () => {
  const sandbox = {
    self: {},
    crypto: globalThis.crypto,
    TextEncoder: globalThis.TextEncoder,
    URL: globalThis.URL,
    Date,
    Math,
    Number,
    String,
    Array,
    Object,
    Set,
    Boolean,
  };
  const licSrc = fs.readFileSync(path.join(EXT_ROOT, "license.js"), "utf8");
  vm.runInNewContext(licSrc, sandbox);

  const hw1 = await sandbox.self.TaxCapLicense.computeHardwareFingerprint({
    os: "win",
    cpu: {
      archName: "x86_64",
      numOfProcessors: 12,
      modelName: "12th Gen Intel(R) Core(TM) i5-12400",
    },
    memory: { capacity: 16 * 1024 ** 3 },
    storage: [{ type: "fixed", capacity: 512_000_000_000 }],
  });
  const hw2 = await sandbox.self.TaxCapLicense.computeHardwareFingerprint({
    os: "win",
    cpu: {
      archName: "x86_64",
      numOfProcessors: 12,
      modelName: "12th Gen Intel(R)   Core(TM) i5-12400",
    },
    memory: { capacity: 16 * 1024 ** 3 },
    storage: [{ type: "fixed", capacity: 512_000_000_000 }],
  });

  assert.match(hw1.deviceId, /^hw_[0-9a-f]{12}$/);
  assert.equal(hw1.deviceId, hw2.deviceId);
  assert.equal(hw1.profile.hasHardwareSignal, true);
  assert.equal(hw1.profile.ramGb, 16);
  assert.equal(hw1.profile.diskGb, 512);
});
