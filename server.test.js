const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const {
  SHIM_ROUTE,
  getMimeType,
  resolveSafePath,
  injectDevShim,
  createServer,
} = require("./server");
const license = require("./license");

test("getMimeType maps web and extension asset extensions accurately", () => {
  assert.equal(getMimeType("sidepanel.html"), "text/html; charset=utf-8");
  assert.equal(getMimeType("sidepanel.js"), "application/javascript; charset=utf-8");
  assert.equal(getMimeType("panel.css"), "text/css; charset=utf-8");
  assert.equal(getMimeType("logo.svg"), "image/svg+xml");
  assert.equal(getMimeType("ort.wasm"), "application/wasm");
  assert.equal(getMimeType("font.woff2"), "font/woff2");
  assert.equal(getMimeType("unknown.bin"), "application/octet-stream");
});

test("resolveSafePath maps root to taxcap-desktop/ui_dist/index.html and blocks directory traversal", () => {
  const root = __dirname;
  assert.equal(
    resolveSafePath("/", root),
    path.join(root, "taxcap-desktop", "ui_dist", "index.html"),
  );
  assert.equal(
    resolveSafePath("/index.html", root),
    path.join(root, "taxcap-desktop", "ui_dist", "index.html"),
  );
  assert.equal(
    resolveSafePath("/assets/app.js", root),
    path.join(root, "taxcap-desktop", "ui_dist", "assets", "app.js"),
  );
  assert.equal(
    resolveSafePath("/extension-captcha/sidepanel.html", root),
    path.join(root, "extension-captcha", "sidepanel.html"),
  );
  assert.equal(resolveSafePath("/../etc/passwd", root), null);
  assert.equal(resolveSafePath("/%2e%2e/secret", root), null);
});

test("injectDevShim injects shim script once right after <head>", () => {
  const input = "<!doctype html><html><head><title>Test</title></head><body></body></html>";
  const injected = injectDevShim(input);
  assert.ok(injected.includes(`<script src="${SHIM_ROUTE}"></script>`));
  assert.equal(injectDevShim(injected), injected);
});

test("license helpers normalize keys, MSTs, and evaluate unactivated state", () => {
  assert.equal(license.normalizeLicenseKey(" tc-minh-8f2a "), "TC-MINH-8F2A");
  assert.equal(license.normalizeMst("0101234567001"), "0101234567-001");
  const evalRes = license.evaluateLocalLicense(license.createEmptyLicenseState());
  assert.equal(evalRes.unlocked, false);
  assert.equal(evalRes.reason, "UNACTIVATED");
});

test("HTTP server serves TaxCap Desktop at root, Extension Captcha at /extension-captcha, shim, health, and 404", async () => {
  const server = createServer(__dirname);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address();
  const base = `http://127.0.0.1:${port}`;

  try {
    const health = await fetch(`${base}/health`);
    assert.equal(health.status, 200);
    assert.deepEqual(await health.json(), { ok: true });

    const rootRes = await fetch(`${base}/`);
    assert.equal(rootRes.status, 200);
    const rootHtml = await rootRes.text();
    assert.ok(rootHtml.includes("TaxCap Desktop"));
    assert.equal(rootHtml.includes(SHIM_ROUTE), false, "Desktop UI must not inject Chrome shim");

    const extRes = await fetch(`${base}/extension-captcha/sidepanel.html`);
    assert.equal(extRes.status, 200);
    const extHtml = await extRes.text();
    assert.ok(extHtml.includes("TaxCap Captcha"));
    assert.ok(extHtml.includes(SHIM_ROUTE), "Extension preview should include dev shim");

    const shimRes = await fetch(`${base}${SHIM_ROUTE}`);
    assert.equal(shimRes.status, 200);
    assert.match(shimRes.headers.get("content-type") || "", /javascript/);

    for (const panelPath of [
      "/panels/hddt/index.html",
      "/panels/hoso/index.html",
      "/panels/captcha/index.html",
    ]) {
      const panelRes = await fetch(`${base}${panelPath}`);
      assert.equal(panelRes.status, 200, `${panelPath} should return 200`);
      const html = await panelRes.text();
      assert.ok(html.includes(SHIM_ROUTE), `${panelPath} should include dev shim`);
    }

    const notFound = await fetch(`${base}/does-not-exist.xyz`);
    assert.equal(notFound.status, 404);

    // Kiểm tra 3 cổng tải mã nguồn gốc (.zip)
    const fullRes = await fetch(`${base}/api/download/full`);
    assert.equal(fullRes.status, 200);
    assert.equal(fullRes.headers.get("content-type"), "application/zip");
    assert.match(
      fullRes.headers.get("content-disposition") || "",
      /TaxCap-Suite-Source-Full\.zip/,
    );
    const fullBuf = Buffer.from(await fullRes.arrayBuffer());
    assert.equal(fullBuf.subarray(0, 4).toString("hex"), "504b0304");
    assert.ok(fullBuf.length > 50_000, "Full bundle ZIP should contain built assets and source");

    const desktopRes = await fetch(`${base}/api/download/desktop`);
    assert.equal(desktopRes.status, 200);
    assert.match(
      desktopRes.headers.get("content-disposition") || "",
      /TaxCap-Desktop-Source\.zip/,
    );
    const desktopBuf = Buffer.from(await desktopRes.arrayBuffer());
    assert.equal(desktopBuf.subarray(0, 4).toString("hex"), "504b0304");

    const extZipRes = await fetch(`${base}/api/download/extension`);
    assert.equal(extZipRes.status, 200);
    assert.match(
      extZipRes.headers.get("content-disposition") || "",
      /TaxCap-Captcha-Extension\.zip/,
    );
    const extZipBuf = Buffer.from(await extZipRes.arrayBuffer());
    assert.equal(extZipBuf.subarray(0, 4).toString("hex"), "504b0304");

    // Chặn tên gói lạ, đường dẫn traversal và phương thức ngoài GET/HEAD
    const badBundle = await fetch(`${base}/api/download/secret`);
    assert.equal(badBundle.status, 404);
    const traversalBundle = await fetch(`${base}/api/download/..%2Fserver.js`);
    assert.equal(traversalBundle.status, 404);
    const postBundle = await fetch(`${base}/api/download/full`, { method: "POST" });
    assert.equal(postBundle.status, 405);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});

