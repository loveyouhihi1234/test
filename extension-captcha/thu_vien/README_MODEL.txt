HƯỚNG DẪN BỔ SUNG MÔ HÌNH ONNX (ddddocr_old.onnx)
=================================================

Thư mục này đã có sẵn:
- charset.json (bảng ký tự giải mã CTC)
- ort/ (ONNX Runtime Web WASM)

Để giải Captcha ảnh PNG/JPEG cục bộ trên các cổng DVC, Thuế điện tử, Tra cứu NNT và 42 cổng mở rộng:
1. Chép tệp `ddddocr_old.onnx` vào chính thư mục này (`extension-captcha/thu_vien/ddddocr_old.onnx`).
2. Vào chrome://extensions → bấm biểu tượng Tải lại (Reload) trên tiện ích TaxCap Captcha.
3. Mở TaxCap Captcha → tab "Cấu hình & Bản quyền" → bấm "Kiểm tra nạp mô hình ONNX" để xác nhận trạng thái Sẵn sàng.

Lưu ý:
- Trên cổng Hóa đơn điện tử (hoadondientu.gdt.gov.vn), tầng 1 & tầng 2 giải Captcha SVG hoạt động tức thì (<5ms) không cần tệp ONNX.
- Tuyệt đối không có ảnh nào bị gửi ra máy chủ bên ngoài.
