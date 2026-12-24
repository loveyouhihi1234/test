const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

// Bảng tra cứu CRC-32 chuẩn IEEE 802.3 (dùng cho định dạng PKZIP)
const CRC32_TABLE = new Uint32Array(256);
for (let i = 0; i < 256; i += 1) {
  let c = i;
  for (let k = 0; k < 8; k += 1) {
    c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
  }
  CRC32_TABLE[i] = c >>> 0;
}

function crc32(buf) {
  let crc = 0xffffffff;
  for (let i = 0; i < buf.length; i += 1) {
    crc = CRC32_TABLE[(crc ^ buf[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function toDosTimeDate(mtime) {
  const d = mtime instanceof Date && !Number.isNaN(mtime.getTime()) ? mtime : new Date();
  const year = Math.max(1980, Math.min(2107, d.getFullYear()));
  const dosTime =
    ((d.getHours() & 0x1f) << 11) |
    ((d.getMinutes() & 0x3f) << 5) |
    ((Math.floor(d.getSeconds() / 2)) & 0x1f);
  const dosDate =
    (((year - 1980) & 0x7f) << 9) |
    (((d.getMonth() + 1) & 0x0f) << 5) |
    (d.getDate() & 0x1f);
  return { dosTime, dosDate };
}

/**
 * Tạo gói nén .zip chuẩn PKZIP (hỗ trợ tên file UTF-8 flag 0x0800, Deflate nén gọn).
 * Thuần Node.js, không gọi shell hay tiến trình con.
 *
 * @param {Array<{ name: string, data: Buffer, mtime?: Date }>} entries
 * @returns {Buffer}
 */
function buildZipBuffer(entries) {
  const localChunks = [];
  const centralChunks = [];
  let offset = 0;

  for (const entry of entries) {
    const cleanName = String(entry.name || "").replace(/\\/g, "/").replace(/^\/+/, "");
    if (!cleanName || cleanName.includes("..")) {
      continue;
    }

    const nameBuf = Buffer.from(cleanName, "utf8");
    const rawBuf = Buffer.isBuffer(entry.data) ? entry.data : Buffer.from(entry.data || "");
    const checksum = crc32(rawBuf);
    const compressedBuf = zlib.deflateRawSync(rawBuf, { level: 6 });

    // Nếu dữ liệu đã nén sẵn (như .png/.jpg/.woff2/.onnx) mà deflate lớn hơn thì lưu Store (method 0)
    const useDeflate = compressedBuf.length < rawBuf.length;
    const method = useDeflate ? 8 : 0;
    const payload = useDeflate ? compressedBuf : rawBuf;
    const { dosTime, dosDate } = toDosTimeDate(entry.mtime);

    // Local File Header (30 bytes + filename)
    const localHeader = Buffer.alloc(30);
    localHeader.writeUInt32LE(0x04034b50, 0); // signature
    localHeader.writeUInt16LE(20, 4); // version needed (2.0)
    localHeader.writeUInt16LE(0x0800, 6); // general purpose bit flag: UTF-8
    localHeader.writeUInt16LE(method, 8); // compression method
    localHeader.writeUInt16LE(dosTime, 10);
    localHeader.writeUInt16LE(dosDate, 12);
    localHeader.writeUInt32LE(checksum, 14);
    localHeader.writeUInt32LE(payload.length, 18);
    localHeader.writeUInt32LE(rawBuf.length, 22);
    localHeader.writeUInt16LE(nameBuf.length, 26);
    localHeader.writeUInt16LE(0, 28); // extra length

    localChunks.push(localHeader, nameBuf, payload);

    // Central Directory File Header (46 bytes + filename)
    const centralHeader = Buffer.alloc(46);
    centralHeader.writeUInt32LE(0x02014b50, 0); // signature
    centralHeader.writeUInt16LE(20, 4); // version made by
    centralHeader.writeUInt16LE(20, 6); // version needed
    centralHeader.writeUInt16LE(0x0800, 8); // UTF-8 flag
    centralHeader.writeUInt16LE(method, 10);
    centralHeader.writeUInt16LE(dosTime, 12);
    centralHeader.writeUInt16LE(dosDate, 14);
    centralHeader.writeUInt32LE(checksum, 16);
    centralHeader.writeUInt32LE(payload.length, 20);
    centralHeader.writeUInt32LE(rawBuf.length, 24);
    centralHeader.writeUInt16LE(nameBuf.length, 28);
    centralHeader.writeUInt16LE(0, 30); // extra length
    centralHeader.writeUInt16LE(0, 32); // comment length
    centralHeader.writeUInt16LE(0, 34); // disk number start
    centralHeader.writeUInt16LE(0, 36); // internal file attrs
    centralHeader.writeUInt32LE(0, 38); // external file attrs
    centralHeader.writeUInt32LE(offset, 42); // relative offset of local header

    centralChunks.push(centralHeader, nameBuf);
    offset += localHeader.length + nameBuf.length + payload.length;
  }

  const centralDir = Buffer.concat(centralChunks);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0); // EOCD signature
  eocd.writeUInt16LE(0, 4); // disk number
  eocd.writeUInt16LE(0, 6); // disk with central dir
  eocd.writeUInt16LE(centralChunks.length / 2, 8); // entries on this disk
  eocd.writeUInt16LE(centralChunks.length / 2, 10); // total entries
  eocd.writeUInt32LE(centralDir.length, 12); // central dir size
  eocd.writeUInt32LE(offset, 16); // central dir offset
  eocd.writeUInt16LE(0, 20); // comment length

  return Buffer.concat([...localChunks, centralDir, eocd]);
}

const EXCLUDED_DIRS = new Set([
  "__pycache__",
  ".pytest_cache",
  "node_modules",
  ".git",
  ".venv",
  "venv",
  ".playwright-cli",
  "dist",
  "build",
  "data",
]);

const EXCLUDED_FILE_PATTERNS = [
  /\.pyc$/i,
  /\.pyo$/i,
  /\.db$/i,
  /\.db-wal$/i,
  /\.db-shm$/i,
  /\.sqlite3?$/i,
  /^\.env(\..+)?$/i,
  /\.log$/i,
  /\.pem$/i,
  /\.key$/i,
  /^\.DS_Store$/i,
  /^Thumbs\.db$/i,
];

function shouldExcludeFile(filename) {
  return EXCLUDED_FILE_PATTERNS.some((re) => re.test(filename));
}

function collectDirectoryEntries(baseDir, zipPrefix, rootDir) {
  const resolvedRoot = path.resolve(rootDir);
  const resolvedBase = path.resolve(baseDir);
  if (
    resolvedBase !== resolvedRoot &&
    !resolvedBase.startsWith(resolvedRoot + path.sep)
  ) {
    throw new Error("Path outside workspace root");
  }
  if (!fs.existsSync(resolvedBase)) {
    return [];
  }

  const entries = [];

  function walk(currentDir) {
    const items = fs.readdirSync(currentDir, { withFileTypes: true });
    items.sort((a, b) => a.name.localeCompare(b.name));

    for (const item of items) {
      const fullPath = path.resolve(currentDir, item.name);
      if (!fullPath.startsWith(resolvedBase + path.sep)) {
        continue;
      }

      const lstat = fs.lstatSync(fullPath);
      if (lstat.isSymbolicLink()) {
        // Bỏ qua symlink để không rò rỉ tệp ngoài thư mục nguồn
        continue;
      }

      if (lstat.isDirectory()) {
        if (EXCLUDED_DIRS.has(item.name)) {
          continue;
        }
        walk(fullPath);
      } else if (lstat.isFile()) {
        if (shouldExcludeFile(item.name)) {
          continue;
        }
        const rel = path.relative(resolvedBase, fullPath).split(path.sep).join("/");
        const zipName = zipPrefix ? `${zipPrefix}/${rel}` : rel;
        entries.push({
          name: zipName,
          data: fs.readFileSync(fullPath),
          mtime: lstat.mtime,
        });
      }
    }
  }

  walk(resolvedBase);
  return entries;
}

const BUNDLE_DEFS = Object.freeze({
  full: {
    filename: "TaxCap-Suite-Source-Full.zip",
    includeDesktop: true,
    includeExtension: true,
  },
  desktop: {
    filename: "TaxCap-Desktop-Source.zip",
    includeDesktop: true,
    includeExtension: false,
  },
  extension: {
    filename: "TaxCap-Captcha-Extension.zip",
    includeDesktop: false,
    includeExtension: true,
  },
});

function buildSourceBundleZip(bundleKey, rootDir) {
  if (!Object.prototype.hasOwnProperty.call(BUNDLE_DEFS, bundleKey)) {
    return null;
  }
  const def = BUNDLE_DEFS[bundleKey];
  const entries = [];

  if (def.includeDesktop) {
    const desktopDir = path.join(rootDir, "taxcap-desktop");
    entries.push(...collectDirectoryEntries(desktopDir, "taxcap-desktop", rootDir));
  }

  if (def.includeExtension) {
    const extDir = path.join(rootDir, "extension-captcha");
    entries.push(...collectDirectoryEntries(extDir, "extension-captcha", rootDir));
  }

  if (bundleKey === "full") {
    const guidePath = path.join(rootDir, "taxcap-desktop", "HUONG_DAN_TEST_NHANH.txt");
    if (fs.existsSync(guidePath)) {
      const stat = fs.lstatSync(guidePath);
      if (stat.isFile()) {
        entries.unshift({
          name: "HUONG_DAN_CAI_DAT.txt",
          data: fs.readFileSync(guidePath),
          mtime: stat.mtime,
        });
      }
    }
  }

  return {
    filename: def.filename,
    entryCount: entries.length,
    buffer: buildZipBuffer(entries),
  };
}

module.exports = {
  BUNDLE_DEFS,
  buildZipBuffer,
  buildSourceBundleZip,
  collectDirectoryEntries,
};
