"""Điểm khởi chạy chính của ứng dụng Windows `TaxCap Desktop` (Python + PyWebView Edge WebView2).

Cách chạy trên Windows 10/11:
    Nhấn đúp `Chay_TaxCap_Desktop.bat`
    hoặc chạy thủ công:
        pip install -r requirements.txt
        python app.py

Giao diện React + TypeScript + Tailwind CSS đã được build sẵn thành thư mục tĩnh `ui_dist/`
và được nạp 100% offline qua HTTP server nội bộ của PyWebView (`http_server=True`) để
tương thích tuyệt đối với ES Modules (`<script type="module">`) trên Edge WebView2.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.bridge import TaxCapDesktopApi
from core.config import APP_NAME, APP_VERSION, get_ui_dist_dir, get_user_data_dir


def _write_crash_log(text: str) -> Path | None:
    try:
        log_path = get_user_data_dir() / "taxcap_error.log"
        log_path.write_text(text, encoding="utf-8")
        return log_path
    except Exception:
        return None


def main() -> int:
    try:
        import webview  # type: ignore
    except ImportError as err:
        print(
            "[LOI] Chua cai dat thu vien pywebview.\n"
            f"Chi tiet: {err}\n"
            "Hay chay: pip install -r requirements.txt",
            file=sys.stderr,
        )
        return 1

    ui_dir = get_ui_dist_dir()
    index_html = ui_dir / "index.html"
    dev_url = os.environ.get("TAXCAP_DEV_URL", "").strip()

    use_local_http = False
    if dev_url:
        entry_url = dev_url
    elif index_html.is_file():
        # Quan trọng: truyền đường dẫn cục bộ + http_server=True để Edge WebView2 nạp
        # `<script type="module">` 100% offline mà không bị chặn CORS như `file://`!
        entry_url = str(index_html)
        use_local_http = True
    else:
        print(
            f"[LOI] Khong tim thay ban build giao dien tai: {index_html}\n"
            "Hay kiem tra thu muc taxcap-desktop/ui_dist/ truoc khi khoi chay.",
            file=sys.stderr,
        )
        return 1

    try:
        api = TaxCapDesktopApi()
        window = webview.create_window(
            title=f"{APP_NAME} v{APP_VERSION}",
            url=entry_url,
            js_api=api,
            width=1440,
            height=900,
            min_size=(1180, 740),
            background_color="#F3F6FA",
        )
        api.attach_window(window)

        # Ưu tiên tuyệt đối Edge WebView2 cài sẵn trên Windows 10/11
        gui_backend = "edgechromium" if sys.platform == "win32" else None
        webview.start(
            gui=gui_backend,
            http_server=use_local_http,
            debug=bool(os.environ.get("TAXCAP_DEBUG")),
        )
        return 0
    except Exception:
        tb = traceback.format_exc()
        log_file = _write_crash_log(tb)
        print("[LOI] TaxCap Desktop gap su co khi khoi chay:\n", file=sys.stderr)
        print(tb, file=sys.stderr)
        if log_file is not None:
            print(f"Da luu chi tiet loi tai: {log_file}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
