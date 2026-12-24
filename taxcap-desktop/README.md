# TaxCap Desktop — Ứng dụng Kế toán Hóa đơn điện tử & Hồ sơ thuế (Windows 10/11)

Ứng dụng Desktop độc lập xây dựng bằng **Python 3.11+ + PyWebView (Edge WebView2)** kết hợp giao diện web hiện đại **React + TypeScript + Vite + Tailwind CSS** nhúng tĩnh 100% offline (`ui_dist/`).

## Kiến trúc hiện có (Chặng 2)
- `core/license/hwid.py` & `core/license/manager.py`: Bộ quản lý bản quyền Google Sheets & thuật toán sinh HWID `hw_<sha256[:12]>` khớp **100% từng ký tự** với Extension `TaxCap Captcha` (dùng Win32 `GlobalMemoryStatusEx`, Registry `ProcessorNameString`, chuẩn hóa `AMD64 -> x86_64`, ổ cứng cố định chia thập phân `1_000_000_000`, làm tròn `Math.round`).
- `tools/verify_hwid.py`: Tiện ích dòng lệnh đối chiếu trực quan từng trường HWID với Extension trên máy Windows.
- `core/storage/dpapi.py` & `core/storage/database.py`: Kho công ty Multi-MST lưu trên SQLite WAL với mật khẩu mã hóa bằng **Windows DPAPI (`Crypt32.dll`)**, cùng bảng bộ nhớ đệm hóa đơn cho đồng bộ thông minh 2 bước.
- `core/bridge.py` & `app.py`: Cầu nối `pywebview.api` kèm cờ dừng luồng nền `threading.Event` và nạp giao diện tĩnh `ui_dist/`.
- `frontend/`: Giao diện React SaaS Mẫu 2 chạy 100% offline (nhúng sẵn font cục bộ Plus Jakarta Sans & JetBrains Mono, Virtual Scroll 5.000+ hóa đơn).

## Khởi chạy trên Windows 10/11
```powershell
pip install -r requirements.txt
python tools/verify_hwid.py
python app.py
```

## Chạy kiểm thử đơn vị Python
```bash
python3 -m unittest discover -s taxcap-desktop/tests -v
```
