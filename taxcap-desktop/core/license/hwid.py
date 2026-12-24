"""Định danh phần cứng HWID khớp 100% từng ký tự với Chrome Extension (`license.js`).

Thuật toán chuẩn từ `license.js`:
    seed = f"taxcap-hw-v1|{os_label}|{cpu_arch}|{cpu_threads}|{cpu_model_raw.lower()}|{ram_gb}|{disk_gb}"
    device_id = f"hw_{sha256(seed)[:12]}"

Chi tiết chuẩn hóa khớp tuyệt đối với Chromium trên Windows 10/11:
1. `os_label`: "Win" / "Mac" / "ChromeOS" / "Linux" / "OS".
2. `cpu_arch`: ép chữ thường và chuẩn hóa `AMD64` -> `x86_64`, `ARM64` -> `arm64`, `i386`/`i686`/`x86` -> `x86_32`.
3. `cpu_model_raw`: trên Windows đọc trực tiếp Registry
   `HKLM\\HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0\\ProcessorNameString`
   (trùng chuỗi Chromium `chrome.system.cpu.getInfo().modelName`), thu gọn khoảng trắng liên tiếp.
4. `ram_gb`: trên Windows gọi Win32 `GlobalMemoryStatusEx().ullTotalPhys` (trùng Chromium `chrome.system.memory.getInfo().capacity`),
   chia `1024**3` rồi làm tròn kiểu `Math.round()` của JavaScript (`floor(x + 0.5)`).
5. `disk_gb`: tổng dung lượng các ổ cứng cố định (`type == "fixed"`, bỏ USB/ổ rời) qua WMI `Win32_DiskDrive`
   (lọc `MediaType` chứa `Fixed hard disk`), chia thập phân `1_000_000_000` (KHÔNG chia GiB!) rồi `Math.round()`.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Any


def js_math_round(value: float) -> int:
    """Mô phỏng chính xác `Math.round()` của JavaScript cho số không âm (làm tròn nửa lên +∞).

    Khác với `round()` mặc định của Python (round-half-to-even), hàm này bảo đảm
    không bị lệch 1GB khi RAM/ổ cứng rơi vào mốc `.5`.
    """
    if value <= 0:
        return 0
    return int(math.floor(value + 0.5))


def normalize_os_label(raw_os: str | None) -> str:
    """Chuẩn hóa nhãn hệ điều hành khớp 100% `normalizeOsLabel` trong `license.js`."""
    s = str(raw_os or "").lower()
    if "win" in s:
        return "Win"
    if "mac" in s or "darwin" in s:
        return "Mac"
    if "cros" in s or "chrome" in s:
        return "ChromeOS"
    if "linux" in s:
        return "Linux"
    return "OS"


def normalize_cpu_arch(raw_arch: str | None) -> str:
    """Chuẩn hóa tên kiến trúc CPU từ Python `platform.machine()` sang chuẩn Chromium `archName`."""
    s = str(raw_arch or "").strip().lower()
    if s in ("amd64", "x64", "x86_64", "x86-64"):
        return "x86_64"
    if s in ("arm64", "aarch64"):
        return "arm64"
    if s in ("x86", "i386", "i686", "x86_32", "x86-32"):
        return "x86_32"
    return s


def extract_short_cpu_model(model_name: str | None) -> str:
    """Rút gọn tên CPU để hiển thị `deviceLabel` khớp 100% `extractShortCpuModel` trong `license.js`."""
    raw = re.sub(r"\s+", " ", str(model_name or "")).strip()
    if not raw:
        return "CPU"

    intel_core = re.search(
        r"\b(i[3579]-[0-9]{4,5}[A-Z0-9]*|Ultra\s+\d+\s+[0-9]{3}[A-Z0-9]*|Xeon[^\s,@]*|N\d{3,4}|J\d{4}|G\d{4}[A-Z]*)\b",
        raw,
        flags=re.IGNORECASE,
    )
    if intel_core:
        return re.sub(r"\s+", " ", intel_core.group(1)).strip()

    amd = re.search(
        r"\b(Ryzen\s+\d+\s+\d{4}[A-Z0-9]*|Athlon\s+[A-Z0-9-]+|EPYC\s+[A-Z0-9-]+)\b",
        raw,
        flags=re.IGNORECASE,
    )
    if amd:
        return re.sub(r"\s+", " ", amd.group(1)).strip()

    apple = re.search(
        r"\b(Apple\s+M\d+(?:\s+(?:Pro|Max|Ultra))?)\b",
        raw,
        flags=re.IGNORECASE,
    )
    if apple:
        return re.sub(r"\s+", " ", apple.group(1)).strip()

    stripped = re.sub(
        r"\(R\)|\(TM\)|CPU|Processor|@\s*[\d.]+\s*GHz|\d+-Core",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(r"\s+", " ", stripped).strip()
    return (stripped or raw)[:24].strip()


def compute_fixed_storage_gb(storage_units: list[dict[str, Any]] | None) -> int:
    """Tính tổng dung lượng (GB thập phân, chia 1e9) của các ổ cứng cố định (`type == 'fixed'`)."""
    if not isinstance(storage_units, list) or not storage_units:
        return 0
    total_bytes = 0
    for unit in storage_units:
        if not isinstance(unit, dict):
            continue
        if str(unit.get("type", "")).lower() != "fixed":
            continue
        try:
            cap = float(unit.get("capacity") or 0)
        except (TypeError, ValueError):
            cap = 0.0
        if cap > 0:
            total_bytes += int(cap)
    if total_bytes <= 0:
        return 0
    return max(1, js_math_round(total_bytes / 1_000_000_000))


@dataclass
class HardwareProfile:
    osLabel: str
    cpuModelRaw: str
    cpuArch: str
    cpuThreads: int
    ramGb: int
    diskGb: int
    deviceLabel: str
    seed: str
    hasHardwareSignal: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HardwareFingerprint:
    deviceId: str
    deviceLabel: str
    profile: HardwareProfile

    def to_dict(self) -> dict[str, Any]:
        return {
            "deviceId": self.deviceId,
            "deviceLabel": self.deviceLabel,
            "profile": self.profile.to_dict(),
        }


def build_hardware_profile(info: dict[str, Any] | None = None) -> HardwareProfile:
    """Tạo hồ sơ phần cứng chuẩn hóa & chuỗi seed y hệt `buildHardwareProfile` trong `license.js`."""
    data = info if isinstance(info, dict) else {}
    cpu = data.get("cpu") if isinstance(data.get("cpu"), dict) else {}
    memory = data.get("memory") if isinstance(data.get("memory"), dict) else {}
    storage = data.get("storage") if isinstance(data.get("storage"), list) else []

    os_label = normalize_os_label(data.get("os") or data.get("platformOs") or "")
    cpu_model_raw = re.sub(r"\s+", " ", str(cpu.get("modelName") or "")).strip()
    cpu_arch = normalize_cpu_arch(cpu.get("archName") or "")

    try:
        cpu_threads = max(0, js_math_round(float(cpu.get("numOfProcessors") or 0)))
    except (TypeError, ValueError):
        cpu_threads = 0

    try:
        ram_bytes = max(0.0, float(memory.get("capacity") or 0))
    except (TypeError, ValueError):
        ram_bytes = 0.0

    ram_gb = max(1, js_math_round(ram_bytes / (1024 * 1024 * 1024))) if ram_bytes > 0 else 0
    disk_gb = compute_fixed_storage_gb(storage)

    short_cpu = extract_short_cpu_model(cpu_model_raw)
    label_parts = [os_label]
    if cpu_model_raw or cpu_threads > 0:
        label_parts.append(f"{short_cpu} ({cpu_threads}T)" if cpu_threads > 0 else short_cpu)
    if ram_gb > 0:
        label_parts.append(f"{ram_gb}GB")
    if disk_gb > 0:
        label_parts.append(f"{disk_gb}GB SSD/HDD")

    seed = f"taxcap-hw-v1|{os_label}|{cpu_arch}|{cpu_threads}|{cpu_model_raw.lower()}|{ram_gb}|{disk_gb}"
    has_signal = bool(cpu_model_raw or cpu_threads > 0 or ram_gb > 0 or disk_gb > 0)

    return HardwareProfile(
        osLabel=os_label,
        cpuModelRaw=cpu_model_raw,
        cpuArch=cpu_arch,
        cpuThreads=cpu_threads,
        ramGb=ram_gb,
        diskGb=disk_gb,
        deviceLabel=" · ".join(label_parts),
        seed=seed,
        hasHardwareSignal=has_signal,
    )


def compute_hardware_fingerprint(info: dict[str, Any] | None = None) -> HardwareFingerprint:
    """Tính `deviceId = hw_<sha256[:12]>` khớp 100% với `computeHardwareFingerprint` trong `license.js`."""
    profile = build_hardware_profile(info)
    digest_hex = hashlib.sha256(profile.seed.encode("utf-8")).hexdigest()
    return HardwareFingerprint(
        deviceId=f"hw_{digest_hex[:12]}",
        deviceLabel=profile.deviceLabel,
        profile=profile,
    )


# ---------------------------------------------------------------------------
# Bộ thu thập thông số phần cứng thật trên Windows / Linux / macOS
# ---------------------------------------------------------------------------

def _read_windows_cpu_model() -> str:
    """Đọc `ProcessorNameString` từ Windows Registry — khớp tuyệt đối với Chromium."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return re.sub(r"\s+", " ", str(value or "")).strip()
    except Exception:
        return ""


def _read_windows_total_ram_bytes() -> int:
    """Đọc tổng RAM vật lý bằng Win32 `GlobalMemoryStatusEx().ullTotalPhys` (giống Chromium)."""
    if sys.platform != "win32":
        return 0
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        fn = ctypes.windll.kernel32.GlobalMemoryStatusEx  # type: ignore[attr-defined]
        fn.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
        fn.restype = ctypes.c_int
        if fn(ctypes.byref(stat)):
            return int(stat.ullTotalPhys)
    except Exception:
        return 0
    return 0


def _read_windows_fixed_disks() -> list[dict[str, Any]]:
    """Đọc danh sách ổ cứng cố định (bỏ qua USB/ổ rời) qua PowerShell/WMI `Win32_DiskDrive`."""
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "Get-CimInstance -ClassName Win32_DiskDrive | "
        "Select-Object MediaType, InterfaceType, Size | ConvertTo-Json -Compress"
    )
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=creation_flags,
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
        units: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            media = str(item.get("MediaType") or "").lower()
            iface = str(item.get("InterfaceType") or "").lower()
            size = int(item.get("Size") or 0)
            if size <= 0:
                continue
            # Chỉ tính ổ cứng cố định (bỏ USB / Removable / External) giống chrome.system.storage
            is_fixed = ("fixed" in media) and ("usb" not in iface) and ("external" not in media)
            units.append({"type": "fixed" if is_fixed else "removable", "capacity": size})
        return units
    except Exception:
        return []


def _read_linux_cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.lower().startswith("model name"):
                    parts = line.split(":", 1)
                    if len(parts) == 2:
                        return re.sub(r"\s+", " ", parts[1]).strip()
    except Exception:
        pass
    return platform.processor() or ""


def _read_linux_total_ram_bytes() -> int:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return kb * 1024
    except Exception:
        pass
    return 0


def _read_linux_fixed_disks() -> list[dict[str, Any]]:
    """Đọc dung lượng các thiết bị block cố định trên Linux (hỗ trợ kiểm thử trên container)."""
    units: list[dict[str, Any]] = []
    block_root = "/sys/block"
    if not os.path.isdir(block_root):
        return units
    try:
        for name in sorted(os.listdir(block_root)):
            if name.startswith(("loop", "ram", "dm-", "sr", "zram")):
                continue
            dev_dir = os.path.join(block_root, name)
            rem_path = os.path.join(dev_dir, "removable")
            size_path = os.path.join(dev_dir, "size")
            if not os.path.isfile(size_path):
                continue
            removable = "0"
            if os.path.isfile(rem_path):
                with open(rem_path, "r", encoding="utf-8") as f:
                    removable = f.read().strip()
            with open(size_path, "r", encoding="utf-8") as f:
                sectors = int(f.read().strip() or "0")
            cap = sectors * 512
            if cap > 0:
                units.append({"type": "removable" if removable == "1" else "fixed", "capacity": cap})
    except Exception:
        pass
    return units


def collect_local_hardware_info() -> dict[str, Any]:
    """Thu thập thông số phần cứng thực tế của máy hiện tại để sinh HWID."""
    if sys.platform == "win32":
        os_name = "win"
        cpu_model = _read_windows_cpu_model() or platform.processor() or ""
        ram_bytes = _read_windows_total_ram_bytes()
        storage = _read_windows_fixed_disks()
    elif sys.platform == "darwin":
        os_name = "mac"
        cpu_model = platform.processor() or ""
        ram_bytes = 0
        storage = []
    else:
        os_name = "linux"
        cpu_model = _read_linux_cpu_model()
        ram_bytes = _read_linux_total_ram_bytes()
        storage = _read_linux_fixed_disks()

    return {
        "os": os_name,
        "cpu": {
            "modelName": cpu_model,
            "archName": normalize_cpu_arch(platform.machine()),
            "numOfProcessors": os.cpu_count() or 0,
        },
        "memory": {
            "capacity": ram_bytes,
        },
        "storage": storage,
    }
