"""Bộ kiểm thử tự động Chặng 2 cho lõi Python của TaxCap Desktop.

Bao gồm:
1. Đối chiếu chéo trực tiếp (Cross-runtime) giữa Chrome Extension `license.js` (Node.js)
   và Python `core/license/hwid.py` trên nhiều cấu hình phần cứng khác nhau -> BẮT BUỘC khớp 100% từng ký tự!
2. Kiểm thử đầy đủ máy trạng thái bản quyền (`evaluate_local_license`, `apply_server_verify_result`,
   chống tua ngược đồng hồ, gia hạn offline 24h, giới hạn MST, chuẩn hóa MST `-ql` & 13 số).
3. Kiểm thử mã hóa/giải mã DPAPI (không rò rỉ plain-text trong `SecretBox`).
4. Kiểm thử SQLite Multi-MST vault, bảo mật ẩn mật khẩu khi liệt kê, và đồng bộ thông minh 2 bước phát hiện đổi `tthai`.
5. Kiểm thử cầu nối PyWebView API (`TaxCapDesktopApi`).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DESKTOP_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = DESKTOP_ROOT.parent
if str(DESKTOP_ROOT) not in sys.path:
    sys.path.insert(0, str(DESKTOP_ROOT))

from core.bridge import TaxCapDesktopApi
from core.license.hwid import compute_hardware_fingerprint, js_math_round, normalize_cpu_arch
from core.license.manager import (
    CLOCK_DRIFT_TOLERANCE_MS,
    CLOCK_ROLLBACK_TOLERANCE_MS,
    LICENSE_CACHE_TTL_MS,
    MAX_OFFLINE_GRACE_MS,
    apply_server_verify_result,
    check_mst_access,
    create_empty_license_state,
    evaluate_local_license,
    increment_pending_usage,
    normalize_mst,
)
from core.storage.database import TaxCapDatabase
from core.storage.dpapi import DPAPICipher, SecretBox


class TestHwidParityWithChrome(unittest.TestCase):
    """Đảm bảo 100% HWID sinh bởi Python trùng khớp từng ký tự với Chrome `license.js`."""

    def test_js_math_round_half_up_matches_javascript(self) -> None:
        # JS Math.round(16.5) === 17 (khác Python built-in round(16.5) == 16!)
        self.assertEqual(js_math_round(16.5), 17)
        self.assertEqual(js_math_round(15.5), 16)
        self.assertEqual(js_math_round(512.49), 512)
        self.assertEqual(js_math_round(512.50), 513)

    def test_arch_normalization(self) -> None:
        self.assertEqual(normalize_cpu_arch("AMD64"), "x86_64")
        self.assertEqual(normalize_cpu_arch("x86_64"), "x86_64")
        self.assertEqual(normalize_cpu_arch("ARM64"), "arm64")
        self.assertEqual(normalize_cpu_arch("i686"), "x86_32")

    def test_exact_character_parity_against_node_license_js(self) -> None:
        license_js_path = WORKSPACE_ROOT / "extension-captcha" / "license.js"
        self.assertTrue(license_js_path.is_file(), "Thiếu extension-captcha/license.js để đối chiếu")

        test_vectors = [
            {
                "os": "win",
                "cpu": {
                    "archName": "x86_64",
                    "numOfProcessors": 12,
                    "modelName": "12th Gen Intel(R) Core(TM) i5-12400",
                },
                "memory": {"capacity": 16 * 1024 * 1024 * 1024},
                "storage": [
                    {"type": "fixed", "capacity": 512_110_190_592},
                    {"type": "removable", "capacity": 64_000_000_000},
                ],
            },
            {
                "os": "win",
                "cpu": {
                    "archName": "x86_64",
                    "numOfProcessors": 16,
                    "modelName": "AMD Ryzen 7 5800H   with Radeon Graphics",
                },
                # Mốc .5 GB để kiểm chứng không dính banker's rounding
                "memory": {"capacity": int(16.5 * 1024 * 1024 * 1024)},
                "storage": [
                    {"type": "fixed", "capacity": 256_500_000_000},
                    {"type": "fixed", "capacity": 1_000_204_886_016},
                ],
            },
            {
                "os": "mac",
                "cpu": {
                    "archName": "arm64",
                    "numOfProcessors": 10,
                    "modelName": "Apple M3 Pro",
                },
                "memory": {"capacity": 18 * 1024 * 1024 * 1024},
                "storage": [{"type": "fixed", "capacity": 500_000_000_000}],
            },
        ]

        node_script = (
            "const lic = require(process.argv[1]);\n"
            "const vectors = JSON.parse(process.argv[2]);\n"
            "(async () => {\n"
            "  const out = [];\n"
            "  for (const v of vectors) {\n"
            "    out.push(await lic.computeHardwareFingerprint(v));\n"
            "  }\n"
            "  process.stdout.write(JSON.stringify(out));\n"
            "})();\n"
        )
        proc = subprocess.run(
            ["node", "-e", node_script, str(license_js_path), json.dumps(test_vectors)],
            capture_output=True,
            text=True,
            check=True,
        )
        js_results = json.loads(proc.stdout)

        for vec, js_res in zip(test_vectors, js_results):
            py_res = compute_hardware_fingerprint(vec).to_dict()
            self.assertEqual(py_res["profile"]["seed"], js_res["profile"]["seed"])
            self.assertEqual(py_res["deviceId"], js_res["deviceId"])
            self.assertEqual(py_res["deviceLabel"], js_res["deviceLabel"])


class TestLicenseStateMachine(unittest.TestCase):
    def test_mst_normalization(self) -> None:
        self.assertEqual(normalize_mst(" 0101234567 -ql "), "0101234567")
        self.assertEqual(normalize_mst("0101234567001"), "0101234567-001")
        self.assertEqual(normalize_mst("0101234567-001-QL"), "0101234567-001")
        self.assertEqual(normalize_mst("invalid"), "")

    def test_active_clock_tamper_and_offline_grace(self) -> None:
        base_now = 1_750_000_000_000
        empty = create_empty_license_state()
        self.assertFalse(evaluate_local_license(empty, base_now)["unlocked"])

        verified = apply_server_verify_result(
            empty,
            {
                "ok": True,
                "userName": "Công ty Kế toán An Phát",
                "expiresAt": "2099-12-31",
                "maxDevices": 2,
                "deviceCount": 1,
                "maxMst": 2,
                "mstList": ["0101234567"],
                "dailyLimit": 500,
                "usedToday": 12,
                "serverNowMs": base_now,
            },
            {"licenseKey": "TC-ANPHAT-9999", "nowMs": base_now},
        )
        ev_ok = evaluate_local_license(verified, base_now + 60_000)
        self.assertTrue(ev_ok["unlocked"])
        self.assertFalse(ev_ok["needsRefresh"])

        # Tua ngược đồng hồ > 5 phút -> khóa cục bộ ngay
        ev_rollback = evaluate_local_license(verified, base_now - CLOCK_ROLLBACK_TOLERANCE_MS - 10_000)
        self.assertFalse(ev_rollback["unlocked"])
        self.assertEqual(ev_rollback["reason"], "CLOCK_TAMPER")

        # Lỗi mạng trong vòng 24h -> vẫn gia hạn tạm 5 phút
        grace = apply_server_verify_result(
            verified,
            {"ok": False, "networkError": True, "message": "Timeout"},
            {"nowMs": base_now + LICENSE_CACHE_TTL_MS + 1000},
        )
        self.assertTrue(evaluate_local_license(grace, base_now + LICENSE_CACHE_TTL_MS + 2000)["unlocked"])

        # Quá 24h mất mạng -> khóa
        expired_grace = apply_server_verify_result(
            verified,
            {"ok": False, "networkError": True, "message": "Offline > 24h"},
            {"nowMs": base_now + MAX_OFFLINE_GRACE_MS + 5000},
        )
        self.assertFalse(evaluate_local_license(expired_grace, base_now + MAX_OFFLINE_GRACE_MS + 6000)["unlocked"])

        # Kiểm tra giới hạn MST
        self.assertTrue(check_mst_access(verified, "0101234567")["allowed"])
        self.assertTrue(check_mst_access(verified, "0309998888")["needsRegister"])

        # Tăng lượt dùng hddt
        bumped = increment_pending_usage(verified, 3, base_now + 10_000, "hddt")
        self.assertEqual(bumped["pendingHddtDelta"], 3)
        self.assertEqual(bumped["pendingUsageDelta"], 3)

        # Kiểm tra lệch giờ server > 1 giờ không được cấp cache 15 phút
        drifted = apply_server_verify_result(
            empty,
            {"ok": True, "expiresAt": "2099-12-31", "serverNowMs": base_now + CLOCK_DRIFT_TOLERANCE_MS + 5000},
            {"licenseKey": "TC-DRIFT-1", "nowMs": base_now},
        )
        self.assertEqual(drifted["cacheExpiresAt"], 0)


class TestStorageDpapiAndBridge(unittest.TestCase):
    def test_dpapi_roundtrip_and_secret_box_masking(self) -> None:
        cipher = DPAPICipher()
        secret = "MatKhau@Thue#2025!"
        enc = cipher.encrypt(secret)
        self.assertNotIn(secret.encode("utf-8"), enc)
        self.assertEqual(cipher.decrypt(enc), secret)

        box = SecretBox(secret)
        self.assertNotIn(secret, repr(box))
        self.assertNotIn(secret, str(box))
        self.assertEqual(box.reveal(), secret)

    def test_database_companies_two_step_sync_and_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            db = TaxCapDatabase(db_path=db_path)

            saved = db.upsert_company(
                {
                    "mst": "0101234567001",
                    "name": "Chi nhánh Công ty TNHH Minh Quang",
                    "entityType": "DN",
                    "hddtUsername": "0101234567-001",
                    "hddtPassword": "SecretHddtPassword!",
                    "dvcUsername": "0101234567-001-ql",
                    "dvcPassword": "SecretDvcPassword!",
                }
            )
            self.assertEqual(saved["mst"], "0101234567-001")
            self.assertTrue(saved["hasHddtPassword"])
            self.assertNotIn("hddtPassword", saved)

            # Liệt kê ra UI không bao giờ chứa mật khẩu gốc
            listed = db.list_companies()
            self.assertEqual(len(listed), 1)
            self.assertNotIn("SecretHddtPassword!", json.dumps(listed))

            # Giải mã nội bộ lấy đúng mật khẩu
            creds = db.get_company_credentials("0101234567001")
            assert creds is not None
            self.assertEqual(creds["hddtPassword"], "SecretHddtPassword!")
            self.assertEqual(creds["dvcPassword"], "SecretDvcPassword!")

            # Đồng bộ thông minh 2 bước: lần 1 thêm mới, lần 2 phát hiện đổi tthai 1 -> 6 (Bị hủy)
            r1 = db.upsert_invoices(
                [
                    {
                        "mstCty": "0101234567-001",
                        "kind": "purchase",
                        "form": "hddt",
                        "id": "inv-001",
                        "khhdon": "C25TAA",
                        "shdon": "0000123",
                        "tdlap": "2025-07-15",
                        "partnerMst": "0301112223",
                        "partnerName": "Công ty Vật tư A",
                        "tgtttbso": 15_000_000,
                        "tthai": 1,
                        "ttxly": 5,
                        "riskLevel": "green",
                    }
                ]
            )
            self.assertEqual(r1, {"inserted": 1, "statusChanged": 0, "unchanged": 0})

            r2 = db.upsert_invoices(
                [
                    {
                        "mstCty": "0101234567-001",
                        "kind": "purchase",
                        "form": "hddt",
                        "id": "inv-001",
                        "khhdon": "C25TAA",
                        "shdon": "0000123",
                        "tdlap": "2025-07-15",
                        "partnerMst": "0301112223",
                        "partnerName": "Công ty Vật tư A",
                        "tgtttbso": 15_000_000,
                        "tthai": 6,
                        "ttxly": 5,
                        "riskLevel": "green",
                    }
                ]
            )
            self.assertEqual(r2, {"inserted": 0, "statusChanged": 1, "unchanged": 0})
            invs = db.list_invoices(mst_cty="0101234567-001")
            self.assertEqual(invs[0]["riskLevel"], "red")

            # Kiểm tra Bridge API
            api = TaxCapDesktopApi(db=db)
            boot = api.get_bootstrap_state()
            self.assertTrue(boot["ok"])
            self.assertEqual(len(boot["companies"]), 1)
            self.assertTrue(boot["licenseStatus"]["deviceId"].startswith("hw_"))
            api.request_stop()
            self.assertTrue(api.is_stop_requested())


if __name__ == "__main__":
    unittest.main()
