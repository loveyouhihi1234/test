const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { buildSourceBundleZip } = require("./zip-packager");

const ROOT_DIR = __dirname;
const SHIM_ROUTE = "/__dev_chrome_shim.js";
const SHIM_TAG = `<script src="${SHIM_ROUTE}"></script>`;

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".ico": "image/x-icon",
  ".wasm": "application/wasm",
  ".onnx": "application/octet-stream",
  ".ttf": "font/ttf",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".txt": "text/plain; charset=utf-8",
};

const DESKTOP_DIST_PREFIX = "/taxcap-desktop/ui_dist";

function getMimeType(filePath) {
  const ext = path.extname(filePath).toLowerCase();
  return MIME_TYPES[ext] || "application/octet-stream";
}

function shouldInjectDevShim(targetPath, rootDir = ROOT_DIR) {
  const desktopDistDir = path.resolve(rootDir, "taxcap-desktop", "ui_dist");
  const resolvedTarget = path.resolve(targetPath);
  if (
    resolvedTarget === desktopDistDir ||
    resolvedTarget.startsWith(desktopDistDir + path.sep)
  ) {
    return false;
  }
  return true;
}

function resolveSafePath(urlPathname, rootDir = ROOT_DIR) {
  let decoded;
  try {
    decoded = decodeURIComponent(urlPathname || "/");
  } catch {
    return null;
  }

  const segments = decoded.split(/[\\/]+/);
  if (segments.includes("..")) {
    return null;
  }

  let relPath = decoded;
  if (relPath === "/" || relPath === "/index.html") {
    relPath = `${DESKTOP_DIST_PREFIX}/index.html`;
  } else if (relPath.startsWith("/assets/")) {
    relPath = `${DESKTOP_DIST_PREFIX}${relPath}`;
  } else if (relPath.endsWith("/")) {
    relPath += "index.html";
  }

  const normalized = path.posix.normalize(relPath);
  if (normalized.includes("..")) {
    return null;
  }

  const resolvedRoot = path.resolve(rootDir);
  const fullPath = path.resolve(resolvedRoot, "." + normalized);
  if (fullPath !== resolvedRoot && !fullPath.startsWith(resolvedRoot + path.sep)) {
    return null;
  }
  return fullPath;
}

function injectDevShim(html) {
  if (typeof html !== "string" || html.includes(SHIM_ROUTE)) {
    return html;
  }
  if (/<head(\s[^>]*)?>/i.test(html)) {
    return html.replace(/<head(\s[^>]*)?>/i, (match) => `${match}\n    ${SHIM_TAG}`);
  }
  return `${SHIM_TAG}\n${html}`;
}

function createServer(rootDir = ROOT_DIR) {
  return http.createServer((req, res) => {
    const reqUrl = new URL(req.url || "/", "http://localhost");
    const pathname = reqUrl.pathname;

    if (pathname === "/health") {
      res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
      res.end(JSON.stringify({ ok: true }));
      return;
    }

    if (pathname.startsWith("/api/download/")) {
      if (req.method !== "GET" && req.method !== "HEAD") {
        res.writeHead(405, { "Content-Type": "text/plain; charset=utf-8" });
        res.end("Method Not Allowed");
        return;
      }
      const bundleKey = pathname.slice("/api/download/".length);
      try {
        const archive = buildSourceBundleZip(bundleKey, rootDir);
        if (!archive) {
          res.writeHead(404, { "Content-Type": "application/json; charset=utf-8" });
          res.end(JSON.stringify({ ok: false, error: "NOT_FOUND" }));
          return;
        }
        res.writeHead(200, {
          "Content-Type": "application/zip",
          "Content-Disposition": `attachment; filename="${archive.filename}"`,
          "Content-Length": String(archive.buffer.length),
          "X-Content-Type-Options": "nosniff",
          "Cache-Control": "no-store",
        });
        if (req.method === "HEAD") {
          res.end();
        } else {
          res.end(archive.buffer);
        }
      } catch {
        res.writeHead(500, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify({ ok: false, error: "PACKAGING_FAILED" }));
      }
      return;
    }

    if (pathname === SHIM_ROUTE) {
      const shimPath = path.join(rootDir, "dev-chrome-shim.js");
      fs.readFile(shimPath, "utf8", (err, content) => {
        if (err) {
          res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
          res.end("Not Found");
          return;
        }
        res.writeHead(200, {
          "Content-Type": "application/javascript; charset=utf-8",
          "Cache-Control": "no-store",
        });
        res.end(content);
      });
      return;
    }

    if (pathname === "/favicon.ico") {
      const iconPath = path.join(rootDir, "icons", "icon-48.png");
      fs.readFile(iconPath, (err, buf) => {
        if (err) {
          res.writeHead(204);
          res.end();
          return;
        }
        res.writeHead(200, { "Content-Type": "image/png" });
        res.end(buf);
      });
      return;
    }

    const filePath = resolveSafePath(pathname, rootDir);
    if (!filePath) {
      res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" });
      res.end("Forbidden");
      return;
    }

    fs.stat(filePath, (statErr, stats) => {
      if (statErr) {
        res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
        res.end("Not Found");
        return;
      }

      const targetPath = stats.isDirectory() ? path.join(filePath, "index.html") : filePath;
      const mimeType = getMimeType(targetPath);

      if (path.extname(targetPath).toLowerCase() === ".html") {
        fs.readFile(targetPath, "utf8", (readErr, html) => {
          if (readErr) {
            res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
            res.end("Not Found");
            return;
          }
          res.writeHead(200, {
            "Content-Type": mimeType,
            "Cache-Control": "no-store",
          });
          const body = shouldInjectDevShim(targetPath, rootDir)
            ? injectDevShim(html)
            : html;
          res.end(body);
        });
        return;
      }

      fs.readFile(targetPath, (readErr, buffer) => {
        if (readErr) {
          res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
          res.end("Not Found");
          return;
        }
        res.writeHead(200, {
          "Content-Type": mimeType,
          "Cache-Control": "no-store",
        });
        res.end(buffer);
      });
    });
  });
}

if (require.main === module) {
  const port = Number(process.env.PORT) || 3000;
  const host = "0.0.0.0";
  const server = createServer(ROOT_DIR);
  server.listen(port, host, () => {
    console.log(`TaxCap Suite preview server running at http://${host}:${port}`);
  });
}

module.exports = {
  SHIM_ROUTE,
  getMimeType,
  resolveSafePath,
  injectDevShim,
  createServer,
};
