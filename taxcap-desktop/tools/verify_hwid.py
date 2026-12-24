#!/usr/bin/env python3
"""Công cụ dòng lệnh kiểm chứng đối chiếu từng trường HWID giữa TaxCap Desktop (Python) và Chrome Extension.

Cách dùng trên máy Windows 10/11:
    python tools/verify_hwid.py

In ra đầy đủ 6 trường cấu thành chuỗi seed `taxcap-hw-v1|...` và mã `hw_<sha256[:12]>`
để đối chiếu trực quan 100% từng ký tự với mã thiết bị hiển thị trong Extension `TaxCap Captcha`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.license.hwid import collect_local_hardware_info, compute_hardware_fingerprint


def main() -> int:
    raw = collect_local_hardware_info()
    fp = compute_hardware_fingerprint(raw)
    p = fp.profile

    print("=" * 68)
    print("TAXCAP DESKTOP — ĐỐI CHIẾU MÃ THIẾT BỊ PHẦN CỨNG (HWID)")
    print("=" * 68)
    print(f"OS Label       : {p.osLabel}")
    print(f"CPU Arch       : {p.cpuArch}")
    print(f"CPU Threads    : {p.cpuThreads}")
    print(f"CPU Model Raw  : {p.cpuModelRaw}")
    print(f"RAM (GB)       : {p.ramGb}")
    print(f"Fixed Disk (GB): {p.diskGb}")
    print("-" * 68)
    print(f"Seed chuẩn hóa : {p.seed}")
    print(f"Device Label   : {fp.deviceLabel}")
    print(f"HWID (DeviceId): {fp.deviceId}")
    print("=" * 68)

    if "--json" in sys.argv:
        print(json.dumps(fp.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
