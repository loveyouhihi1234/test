# TaxCap Captcha — Chrome Extension (Manifest V3)

Tiện ích trình duyệt tinh gọn chuyên giải & tự điền Captcha **100% cục bộ** (SVG 3 tầng + ONNX WASM) cho **46 cổng** Thuế, BHXH, Hải quan, Ngân hàng và NCC Hóa đơn điện tử.

## Đặc điểm chính
- **Siêu gọn & Sạch quyền:** Đã tách hoàn toàn phân hệ tải HĐĐT và Hồ sơ thuế sang `TaxCap Desktop`; gỡ bỏ quyền `downloads`, font PDF và toàn bộ script/giao diện thừa.
- **Mở icon vào thẳng Captcha & Bản quyền:** Không còn thanh 3 tab trung gian hay khung iframe lồng nhau.
- **Đồng bộ 100% bản quyền & HWID với TaxCap Desktop:** Dùng chung URL Google Apps Script và công thức mã thiết bị phần cứng `hw_<sha256[:12]>`; cài song song trên cùng 1 máy Windows chỉ tính 1 thiết bị.
- **Bảo mật tuyệt đối:** Giải Captcha cục bộ bằng SVG và `ddddocr_old.onnx` (ONNX Runtime WASM) qua Offscreen Document, không gửi ảnh ra ngoài, không tự động bấm gửi form.

## Cài đặt chế độ nhà phát triển (Chrome / Edge / Cốc Cốc)
1. Chép tệp mô hình `ddddocr_old.onnx` vào thư mục `extension-captcha/thu_vien/ddddocr_old.onnx`.
2. Mở trang `chrome://extensions` (hoặc `edge://extensions`).
3. Bật **Chế độ dành cho nhà phát triển (Developer mode)**.
4. Bấm **Tải tiện ích đã giải nén (Load unpacked)** và chọn thư mục `extension-captcha/`.
5. Ghim biểu tượng **TaxCap Captcha** lên thanh công cụ, bấm mở và nhập mã kích hoạt.
