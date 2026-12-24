"""Cấu hình trung tâm cho TaxCap Desktop.

Giữ nguyên URL Google Apps Script đồng bộ bản quyền dùng chung với Extension TaxCap Captcha,
và định nghĩa các đường dẫn lưu trữ cục bộ (SQLite, hồ sơ WebView2, tài nguyên nền trống đồng, ONNX).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "TaxCap Desktop"
APP_VERSION = "1.0.0"

# Khóa cứng URL Google Apps Script giống hệt Extension TaxCap Captcha (config.js)
HARDCODED_LICENSE_API_URL = (
    "https://script.google.com/macros/s/"
    "AKfycbzWLgZ-zsMHmkPYzoAbFHgmXWf6KuyzFX3myRXSoZfS05J0Lag6iRuGzWZjwBD8WiT8/exec"
)


def get_app_root() -> Path:
    """Trả về thư mục gốc mã nguồn hoặc thư mục chứa file .exe sau khi đóng gói."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_user_data_dir() -> Path:
    """Trả về thư mục dữ liệu người dùng ổn định theo máy (Windows: %APPDATA%\\TaxCapDesktop)."""
    custom = os.environ.get("TAXCAP_DATA_DIR", "").strip()
    if custom:
        path = Path(custom).expanduser().resolve()
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        path = Path(appdata) / "TaxCapDesktop"
    else:
        path = Path.home() / ".taxcap_desktop"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_database_path() -> Path:
    return get_user_data_dir() / "taxcap_desktop.db"


def get_assets_dir() -> Path:
    assets_dir = get_user_data_dir() / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    return assets_dir


def get_bundled_assets_dir() -> Path:
    """Thư mục chứa tài nguyên tĩnh đóng gói sẵn kèm mã nguồn (SVG templates, BANG_SVG, charset.json)."""
    root = get_app_root()
    candidate = root / "assets"
    if candidate.exists():
        return candidate
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "assets"
        if bundled.exists():
            return bundled
    return candidate


def get_profiles_root_dir() -> Path:
    profiles_dir = get_user_data_dir() / "webview_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    return profiles_dir


def get_default_output_dir() -> Path:
    out_dir = Path.home() / "Documents" / "TaxCapDesktop"
    return out_dir


def get_ui_dist_dir() -> Path:
    """Thư mục chứa bản build tĩnh React/Vite nhúng 100% offline."""
    root = get_app_root()
    bundled = root / "ui_dist"
    if bundled.exists():
        return bundled
    # Hỗ trợ khi đóng gói PyInstaller (--onefile giải nén vào sys._MEIPASS)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "ui_dist"
        if candidate.exists():
            return candidate
    return bundled


DEFAULT_APP_SETTINGS = {
    "outputDir": str(get_default_output_dir()),
    "onnxModelPath": "",
    "pdfScaleMode": "fixed_53",  # fixed_53 | auto_fit
    "pdfFixedScale": 53,
    "pdfWorkerCount": 3,
    "pdfInsertBlankDuplex": True,
    "patientMode": True,
    "delayMs": 2000,
    "bgImageCached": False,
    "signImageCached": False,
}
