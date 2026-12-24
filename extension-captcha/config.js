// Cấu hình mặc định của TaxCap Captcha (giải cục bộ 100% bằng SVG 3 tầng + ONNX WASM)
// Giữ nguyên URL Google Apps Script đồng bộ bản quyền dùng chung với TaxCap Desktop.
self.TAXCAP_DEFAULTS = {
  solverMode: "local-onnx",
  licenseApiUrl:
    "https://script.google.com/macros/s/AKfycbzWLgZ-zsMHmkPYzoAbFHgmXWf6KuyzFX3myRXSoZfS05J0Lag6iRuGzWZjwBD8WiT8/exec",
  enabled: true,
  pausedUntil: 0,
  portals: {
    hddt: true,
    tdt: true,
    dvc: true,
    tracuunnt: true,
    ext_gov: true,
    ext_bank: true,
    ext_invoice: true,
  },
};
