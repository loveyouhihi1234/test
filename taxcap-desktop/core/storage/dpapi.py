"""Mã hóa mật khẩu tài khoản Thuế cục bộ bằng Windows DPAPI (`Crypt32.dll`).

Nguyên tắc bảo mật:
- Trên Windows 10/11: dùng thẳng `CryptProtectData` / `CryptUnprotectData` của hệ điều hành
  với cờ `CRYPTPROTECT_UI_FORBIDDEN (0x01)` và entropy cố định theo ứng dụng.
  Khóa mã hóa gắn chặt với tài khoản Windows hiện hành; tệp `.db` bị sao chép sang máy khác
  không thể giải mã được mật khẩu.
- Trên môi trường phi-Windows (Linux/macOS phục vụ chạy unit test CI): dùng cơ chế mã hóa
  đối xứng tạm gắn khóa cục bộ `dev:` (có cảnh báo rõ không phải DPAPI Windows).
- Tuyệt đối không ghi mật khẩu hoặc chuỗi giải mã ra log hay `repr()`.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import os
import sys
from ctypes import wintypes

DPAPI_ENTROPY = b"TaxCapDesktop-DPAPI-v1"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


class DPAPICipher:
    """Bộ mã hóa/giải mã chuỗi nhạy cảm bằng Windows DPAPI (hoặc dự phòng kiểm thử phi-Windows)."""

    def __init__(self, machine_salt: bytes | None = None) -> None:
        self._is_windows = sys.platform == "win32"
        self._salt = machine_salt or DPAPI_ENTROPY

    @property
    def backend_name(self) -> str:
        return "windows-dpapi" if self._is_windows else "dev-local-cipher"

    def encrypt(self, plaintext: str) -> bytes:
        """Mã hóa chuỗi UTF-8 thành blob nhị phân lưu thẳng vào cột BLOB của SQLite."""
        if not plaintext:
            return b""
        raw = plaintext.encode("utf-8")
        if self._is_windows:
            return b"dpapi:" + self._win_protect(raw)
        return b"dev:" + self._fallback_encrypt(raw)

    def decrypt(self, blob: bytes | memoryview | None) -> str:
        """Giải mã blob nhị phân từ SQLite về chuỗi UTF-8 gốc (không bao giờ in ra log)."""
        if not blob:
            return ""
        data = bytes(blob)
        if data.startswith(b"dpapi:"):
            if not self._is_windows:
                raise RuntimeError("Dữ liệu mã hóa bằng Windows DPAPI chỉ giải mã được trên Windows.")
            return self._win_unprotect(data[6:]).decode("utf-8")
        if data.startswith(b"dev:"):
            return self._fallback_decrypt(data[4:]).decode("utf-8")
        raise ValueError("Định dạng dữ liệu mật khẩu mã hóa không hợp lệ.")

    def _win_protect(self, data: bytes) -> bytes:
        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        buf_in = ctypes.create_string_buffer(data, len(data))
        blob_in = _DATA_BLOB(len(data), ctypes.cast(buf_in, ctypes.POINTER(ctypes.c_char)))

        buf_ent = ctypes.create_string_buffer(self._salt, len(self._salt))
        blob_ent = _DATA_BLOB(len(self._salt), ctypes.cast(buf_ent, ctypes.POINTER(ctypes.c_char)))

        blob_out = _DATA_BLOB()
        ok = crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "TaxCapDesktopSecret",
            ctypes.byref(blob_ent),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError("Windows DPAPI CryptProtectData thất bại.")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            if blob_out.pbData:
                kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))

    def _win_unprotect(self, encrypted: bytes) -> bytes:
        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        buf_in = ctypes.create_string_buffer(encrypted, len(encrypted))
        blob_in = _DATA_BLOB(len(encrypted), ctypes.cast(buf_in, ctypes.POINTER(ctypes.c_char)))

        buf_ent = ctypes.create_string_buffer(self._salt, len(self._salt))
        blob_ent = _DATA_BLOB(len(self._salt), ctypes.cast(buf_ent, ctypes.POINTER(ctypes.c_char)))

        blob_out = _DATA_BLOB()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            ctypes.byref(blob_ent),
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            raise OSError("Windows DPAPI CryptUnprotectData thất bại (sai tài khoản Windows hoặc dữ liệu hỏng).")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            if blob_out.pbData:
                kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))

    def _fallback_key(self) -> bytes:
        identity = f"{os.getuid() if hasattr(os, 'getuid') else 0}:{os.path.expanduser('~')}".encode("utf-8")
        return hashlib.sha256(self._salt + b"|" + identity).digest()

    def _fallback_encrypt(self, raw: bytes) -> bytes:
        nonce = os.urandom(16)
        key = self._fallback_key()
        stream = bytearray()
        counter = 0
        while len(stream) < len(raw):
            block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            stream.extend(block)
            counter += 1
        cipher = bytes(a ^ b for a, b in zip(raw, stream))
        mac = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        return base64.b64encode(nonce + mac + cipher)

    def _fallback_decrypt(self, payload: bytes) -> bytes:
        decoded = base64.b64decode(payload)
        if len(decoded) < 48:
            raise ValueError("Dữ liệu mã hóa cục bộ bị cắt ngắn.")
        nonce = decoded[:16]
        mac = decoded[16:48]
        cipher = decoded[48:]
        key = self._fallback_key()
        expected = hmac.new(key, nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            raise ValueError("Chữ ký toàn vẹn mật khẩu cục bộ không khớp.")
        stream = bytearray()
        counter = 0
        while len(stream) < len(cipher):
            block = hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            stream.extend(block)
            counter += 1
        return bytes(a ^ b for a, b in zip(cipher, stream))


class SecretBox:
    """Vỏ bọc chuỗi bí mật chặn rò rỉ trong log/repr."""

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "SecretBox(***)"

    def __str__(self) -> str:
        return "***"
