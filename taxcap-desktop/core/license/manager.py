"""Bộ quản lý bản quyền TaxCap Desktop — Port 1-1 từ `license.js` của Chrome Extension.

Bảo toàn tuyệt đối 100% nghiệp vụ bản quyền:
- Cache xác thực 15 phút (`LICENSE_CACHE_TTL_MS`), gia hạn tạm 5 phút khi mạng lỗi (`GRACE_RETRY_TTL_MS`),
  tối đa 24 giờ offline (`MAX_OFFLINE_GRACE_MS`).
- Gom 10 lượt mới đồng bộ 1 lần (`USAGE_SYNC_BATCH_SIZE = 10`).
- Chống tua ngược đồng hồ > 5 phút (`CLOCK_ROLLBACK_TOLERANCE_MS`) & lệch giờ server > 1 giờ (`CLOCK_DRIFT_TOLERANCE_MS`).
- Chuẩn hóa MST (bỏ khoảng trắng, bỏ hậu tố `-ql`, MST 13 số `xxxxxxxxxx-xxx` tính là 1 MST riêng).
- `MST_LIMIT` chỉ chặn MST vượt hạn mức, không khóa toàn bộ key.
- Gọi thật Google Apps Script khóa cứng (cùng hệ thống Google Sheets với Extension TaxCap Captcha).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

from core.config import HARDCODED_LICENSE_API_URL
from core.license.hwid import collect_local_hardware_info, compute_hardware_fingerprint

LICENSE_CACHE_TTL_MS = 15 * 60 * 1000
GRACE_RETRY_TTL_MS = 5 * 60 * 1000
MAX_OFFLINE_GRACE_MS = 24 * 60 * 60 * 1000
USAGE_SYNC_BATCH_SIZE = 10
CLOCK_ROLLBACK_TOLERANCE_MS = 5 * 60 * 1000
CLOCK_DRIFT_TOLERANCE_MS = 60 * 60 * 1000
FRESH_VERIFY_WINDOW_MS = 10 * 1000


def now_ms() -> int:
    return int(time.time() * 1000)


def get_today_date_key(timestamp_ms: int | None = None) -> str:
    """Trả về ngày YYYY-MM-DD theo múi giờ Việt Nam (UTC+7) khớp Google Sheets."""
    ts = now_ms() if timestamp_ms is None else int(timestamp_ms)
    vn_sec = (ts + 7 * 60 * 60 * 1000) / 1000.0
    return datetime.fromtimestamp(vn_sec, tz=timezone.utc).strftime("%Y-%m-%d")


def normalize_license_key(raw: Any) -> str:
    return re.sub(r"[^A-Z0-9-]", "", str(raw or "").strip().upper())


def normalize_license_api_url(raw: Any) -> str:
    return re.sub(r"/+$", "", str(raw or "").strip())


def is_valid_apps_script_url(url: Any) -> bool:
    clean = normalize_license_api_url(url)
    return bool(re.match(r"^https://script\.(google|googleusercontent)\.com/.+", clean, flags=re.I))


def resolve_effective_api_url(
    input_url: str = "",
    saved_url: str = "",
    hardcoded_default_url: str = HARDCODED_LICENSE_API_URL,
) -> str:
    """Khóa cứng URL Google Apps Script nếu đã khai báo sẵn trong `core/config.py`."""
    locked = normalize_license_api_url(hardcoded_default_url)
    if locked:
        return locked
    return normalize_license_api_url(input_url or saved_url or "")


def normalize_mst(raw: Any) -> str:
    """Chuẩn hóa MST: bỏ khoảng trắng, bỏ hậu tố `-ql`, MST 13 số thành `xxxxxxxxxx-xxx`."""
    cleaned = re.sub(r"\s+", "", str(raw or "").strip())
    cleaned = re.sub(r"-ql$", "", cleaned, flags=re.IGNORECASE)
    if re.match(r"^\d{10}-\d{3}$", cleaned):
        return cleaned
    if re.match(r"^\d{13}$", cleaned):
        return f"{cleaned[:10]}-{cleaned[10:]}"
    if re.match(r"^\d{10}$", cleaned):
        return cleaned
    return ""


def normalize_mst_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = raw
    else:
        items = [x for x in re.split(r"[\s,;]+", str(raw or "")) if x]
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = normalize_mst(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def create_empty_license_state(
    default_api_url: str = HARDCODED_LICENSE_API_URL,
    preserved_last_seen_ms: int = 0,
) -> dict[str, Any]:
    return {
        "licenseKey": "",
        "licenseApiUrl": normalize_license_api_url(default_api_url),
        "userName": "",
        "status": "UNACTIVATED",
        "expiresAt": "",
        "maxDevices": 1,
        "deviceCount": 0,
        "maxMst": 0,
        "mstList": [],
        "deviceLabels": [],
        "dailyLimit": 0,
        "baseUsedToday": 0,
        "usedDate": "",
        "totalSolved": 0,
        "captchaCount": 0,
        "hddtCount": 0,
        "hosoCount": 0,
        "pendingUsageDelta": 0,
        "pendingCaptchaDelta": 0,
        "pendingHddtDelta": 0,
        "pendingHosoDelta": 0,
        "verifiedAt": 0,
        "cacheExpiresAt": 0,
        "lastSeenMs": max(0, _safe_int(preserved_last_seen_ms, 0)),
        "lastServerNowMs": 0,
        "serverClockOffsetMs": 0,
        "lastVerifyOk": False,
        "lastError": "",
        "lastReason": "",
    }


def normalize_license_state(
    raw: dict[str, Any] | None,
    default_api_url: str = HARDCODED_LICENSE_API_URL,
) -> dict[str, Any]:
    locked_url = normalize_license_api_url(default_api_url)
    base = create_empty_license_state(locked_url)
    if not isinstance(raw, dict):
        return base

    pending_captcha = max(0, _safe_int(raw.get("pendingCaptchaDelta"), 0))
    pending_hddt = max(0, _safe_int(raw.get("pendingHddtDelta"), 0))
    pending_hoso = max(0, _safe_int(raw.get("pendingHosoDelta"), 0))
    raw_pending_total = max(0, _safe_int(raw.get("pendingUsageDelta"), 0))
    sum_pending = pending_captcha + pending_hddt + pending_hoso
    effective_pending_captcha = raw_pending_total if (sum_pending == 0 and raw_pending_total > 0) else pending_captcha
    effective_pending_total = max(raw_pending_total, sum_pending)

    raw_labels = raw.get("deviceLabels")
    device_labels = (
        [str(s or "").strip() for s in raw_labels if str(s or "").strip()]
        if isinstance(raw_labels, list)
        else []
    )

    merged = {**base, **raw}
    merged.update(
        {
            "licenseKey": normalize_license_key(raw.get("licenseKey")),
            "licenseApiUrl": resolve_effective_api_url("", str(raw.get("licenseApiUrl") or ""), locked_url),
            "maxDevices": max(1, _safe_int(raw.get("maxDevices"), 1)),
            "deviceCount": max(0, _safe_int(raw.get("deviceCount"), 0)),
            "maxMst": max(0, _safe_int(raw.get("maxMst"), 0)),
            "mstList": normalize_mst_list(raw.get("mstList")),
            "deviceLabels": device_labels,
            "dailyLimit": max(0, _safe_int(raw.get("dailyLimit"), 0)),
            "baseUsedToday": max(0, _safe_int(raw.get("baseUsedToday"), 0)),
            "totalSolved": max(0, _safe_int(raw.get("totalSolved"), 0)),
            "captchaCount": max(0, _safe_int(raw.get("captchaCount"), 0)),
            "hddtCount": max(0, _safe_int(raw.get("hddtCount"), 0)),
            "hosoCount": max(0, _safe_int(raw.get("hosoCount"), 0)),
            "pendingUsageDelta": effective_pending_total,
            "pendingCaptchaDelta": effective_pending_captcha,
            "pendingHddtDelta": pending_hddt,
            "pendingHosoDelta": pending_hoso,
            "verifiedAt": _safe_int(raw.get("verifiedAt"), 0),
            "cacheExpiresAt": _safe_int(raw.get("cacheExpiresAt"), 0),
            "lastSeenMs": max(0, _safe_int(raw.get("lastSeenMs"), 0)),
            "lastServerNowMs": max(0, _safe_int(raw.get("lastServerNowMs"), 0)),
            "serverClockOffsetMs": _safe_int(raw.get("serverClockOffsetMs"), 0),
            "lastVerifyOk": bool(raw.get("lastVerifyOk")),
        }
    )
    return merged


def is_expired_date(expires_at: Any, today_key: str) -> bool:
    clean = str(expires_at or "").strip().upper()
    if not clean or clean in ("FOREVER", "VĨNH VIỄN"):
        return False
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", clean):
        return False
    return today_key > clean


def format_status_message(reason: str, fallback: str = "") -> str:
    messages = {
        "UNACTIVATED": "Chưa nhập mã kích hoạt — hãy kích hoạt để sử dụng.",
        "NOT_FOUND": "Mã kích hoạt không tồn tại trên hệ thống.",
        "LOCKED": "Tài khoản đã bị Admin tạm khóa.",
        "EXPIRED": "Mã kích hoạt đã hết hạn sử dụng.",
        "DEVICE_LIMIT": "Mã này đã đạt giới hạn số thiết bị cho phép. Liên hệ Admin để Reset thiết bị.",
        "MST_LIMIT": "Mã kích hoạt đã đạt giới hạn số lượng Mã số thuế cho phép.",
        "DAILY_LIMIT": "Bạn đã dùng hết hạn mức lượt trong ngày hôm nay.",
        "CLOCK_TAMPER": "Phát hiện đồng hồ máy tính bị chỉnh lệch — cần xác thực lại với máy chủ.",
        "NO_API_URL": "Chưa cấu hình URL Google Apps Script.",
    }
    return messages.get(reason, fallback or "Không thể xác thực mã kích hoạt.")


def detect_clock_anomaly(state: dict[str, Any], current_ms: int) -> dict[str, bool]:
    last_seen = _safe_int(state.get("lastSeenMs"), 0)
    last_srv = _safe_int(state.get("lastServerNowMs"), 0)
    offset = _safe_int(state.get("serverClockOffsetMs"), 0)

    rollback = last_seen > 0 and current_ms < last_seen - CLOCK_ROLLBACK_TOLERANCE_MS
    server_drift = last_srv > 0 and abs(offset) > CLOCK_DRIFT_TOLERANCE_MS
    behind_server = last_srv > 0 and current_ms < last_srv - CLOCK_ROLLBACK_TOLERANCE_MS
    return {
        "rollback": rollback,
        "serverDrift": server_drift,
        "behindServer": behind_server,
        "tampered": rollback or server_drift or behind_server,
    }


def evaluate_local_license(
    raw_state: dict[str, Any] | None,
    current_ms: int | None = None,
) -> dict[str, Any]:
    """Đánh giá trạng thái bản quyền cục bộ giống hệt `evaluateLocalLicense` trong `license.js`."""
    ts = now_ms() if current_ms is None else int(current_ms)
    state = normalize_license_state(raw_state)
    clock = detect_clock_anomaly(state, ts)
    effective_now = max(ts, state["lastSeenMs"], state["lastServerNowMs"])
    today = get_today_date_key(effective_now)

    if not state["licenseKey"]:
        return {
            "unlocked": False,
            "needsRefresh": False,
            "clockTampered": False,
            "reason": "UNACTIVATED",
            "message": format_status_message("UNACTIVATED"),
            "effectiveUsedToday": 0,
            "remainingToday": None,
            "msUntilRefresh": 0,
        }

    for hard_reason in ("LOCKED", "NOT_FOUND", "DEVICE_LIMIT"):
        if state["status"] == hard_reason or state["lastReason"] == hard_reason:
            return {
                "unlocked": False,
                "needsRefresh": True,
                "clockTampered": clock["tampered"],
                "reason": hard_reason,
                "message": state["lastError"] or format_status_message(hard_reason),
                "effectiveUsedToday": state["baseUsedToday"] if hard_reason == "LOCKED" else 0,
                "remainingToday": None,
                "msUntilRefresh": 0,
            }

    if (
        state["status"] == "EXPIRED"
        or state["lastReason"] == "EXPIRED"
        or (state["lastVerifyOk"] and is_expired_date(state["expiresAt"], today))
    ):
        return {
            "unlocked": False,
            "needsRefresh": True,
            "clockTampered": clock["tampered"],
            "reason": "EXPIRED",
            "message": state["lastError"] or format_status_message("EXPIRED"),
            "effectiveUsedToday": 0,
            "remainingToday": None,
            "msUntilRefresh": 0,
        }

    if not state["lastVerifyOk"]:
        return {
            "unlocked": False,
            "needsRefresh": True,
            "clockTampered": clock["tampered"],
            "reason": state["lastReason"] or "UNVERIFIED",
            "message": state["lastError"] or format_status_message("UNACTIVATED"),
            "effectiveUsedToday": 0,
            "remainingToday": None,
            "msUntilRefresh": 0,
        }

    just_verified = (
        state["verifiedAt"] > 0
        and ts >= state["verifiedAt"]
        and (ts - state["verifiedAt"]) <= FRESH_VERIFY_WINDOW_MS
    )
    if clock["rollback"] or (clock["tampered"] and not just_verified):
        used_now = state["baseUsedToday"] + state["pendingUsageDelta"]
        return {
            "unlocked": False,
            "needsRefresh": True,
            "clockTampered": True,
            "reason": "CLOCK_TAMPER",
            "message": format_status_message("CLOCK_TAMPER"),
            "effectiveUsedToday": used_now,
            "remainingToday": max(0, state["dailyLimit"] - used_now) if state["dailyLimit"] > 0 else None,
            "msUntilRefresh": 0,
        }

    base_today = state["baseUsedToday"] if state["usedDate"] == today else 0
    effective_used = base_today + state["pendingUsageDelta"]
    remaining_today = (
        max(0, state["dailyLimit"] - effective_used) if state["dailyLimit"] > 0 else None
    )

    if state["dailyLimit"] > 0 and effective_used >= state["dailyLimit"]:
        return {
            "unlocked": False,
            "needsRefresh": ts >= state["cacheExpiresAt"],
            "clockTampered": clock["tampered"],
            "reason": "DAILY_LIMIT",
            "message": format_status_message("DAILY_LIMIT"),
            "effectiveUsedToday": effective_used,
            "remainingToday": 0,
            "msUntilRefresh": max(0, state["cacheExpiresAt"] - ts),
        }

    ms_until_refresh = 0 if clock["tampered"] else max(0, state["cacheExpiresAt"] - ts)
    needs_refresh = (
        clock["tampered"]
        or ts >= state["cacheExpiresAt"]
        or state["pendingUsageDelta"] >= USAGE_SYNC_BATCH_SIZE
        or (bool(state["usedDate"]) and state["usedDate"] != today)
    )

    return {
        "unlocked": True,
        "needsRefresh": needs_refresh,
        "clockTampered": clock["tampered"],
        "reason": "ACTIVE",
        "message": "Đang hoạt động",
        "effectiveUsedToday": effective_used,
        "remainingToday": remaining_today,
        "msUntilRefresh": ms_until_refresh,
    }


def check_mst_access(raw_state: dict[str, Any] | None, raw_mst: str) -> dict[str, Any]:
    state = normalize_license_state(raw_state)
    mst = normalize_mst(raw_mst)
    if not mst:
        return {
            "allowed": True,
            "mst": "",
            "needsRegister": False,
            "maxMst": state["maxMst"],
            "mstList": state["mstList"],
        }
    if mst in state["mstList"]:
        return {
            "allowed": True,
            "mst": mst,
            "needsRegister": False,
            "maxMst": state["maxMst"],
            "mstList": state["mstList"],
        }
    if state["maxMst"] == 0:
        return {
            "allowed": True,
            "mst": mst,
            "needsRegister": len(state["mstList"]) < 50,
            "maxMst": 0,
            "mstList": state["mstList"],
        }
    if len(state["mstList"]) < state["maxMst"]:
        return {
            "allowed": True,
            "mst": mst,
            "needsRegister": True,
            "maxMst": state["maxMst"],
            "mstList": state["mstList"],
        }
    return {
        "allowed": False,
        "reason": "MST_LIMIT",
        "mst": mst,
        "needsRegister": False,
        "maxMst": state["maxMst"],
        "mstList": state["mstList"],
        "message": (
            f"Mã kích hoạt chỉ cho phép tối đa {state['maxMst']} MST. "
            f"MST hiện tại ({mst}) chưa được gắn. "
            f"Danh sách đã gắn: {', '.join(state['mstList'])}. "
            "Liên hệ Admin để Reset hoặc mở rộng MST."
        ),
    }


def apply_server_verify_result(
    prev_raw: dict[str, Any] | None,
    server_data: dict[str, Any] | None,
    ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    context = ctx if isinstance(ctx, dict) else {}
    ts = _safe_int(context.get("nowMs"), 0) or now_ms()
    hardcoded_url = str(context.get("hardcodedApiUrl") or HARDCODED_LICENSE_API_URL)
    prev = normalize_license_state(prev_raw, hardcoded_url or str(context.get("licenseApiUrl") or ""))
    license_key = normalize_license_key(context.get("licenseKey") or prev["licenseKey"])
    license_api_url = resolve_effective_api_url(
        str(context.get("licenseApiUrl") or ""),
        prev["licenseApiUrl"],
        hardcoded_url,
    )

    sent_delta = max(0, _safe_int(context.get("sentDelta"), 0))
    sent_captcha = (
        max(0, _safe_int(context.get("sentCaptchaDelta"), 0))
        if "sentCaptchaDelta" in context
        else sent_delta
    )
    sent_hddt = max(0, _safe_int(context.get("sentHddtDelta"), 0))
    sent_hoso = max(0, _safe_int(context.get("sentHosoDelta"), 0))

    srv = server_data if isinstance(server_data, dict) else {}
    server_now_ms = _safe_int(srv.get("serverNowMs"), 0)
    next_last_seen = max(prev["lastSeenMs"], ts, server_now_ms)
    next_last_srv = server_now_ms or prev["lastServerNowMs"]
    next_offset = (server_now_ms - ts) if server_now_ms > 0 else prev["serverClockOffsetMs"]
    clock_drifted = server_now_ms > 0 and abs(server_now_ms - ts) > CLOCK_DRIFT_TOLERANCE_MS
    today = get_today_date_key(server_now_ms or next_last_seen)

    if srv.get("ok") is True:
        expires_at = str(srv.get("expiresAt") or "FOREVER")
        if is_expired_date(expires_at, today):
            return {
                **prev,
                "licenseKey": license_key,
                "licenseApiUrl": license_api_url,
                "userName": str(srv.get("userName") or prev["userName"] or ""),
                "status": "EXPIRED",
                "expiresAt": expires_at,
                "lastSeenMs": next_last_seen,
                "lastServerNowMs": next_last_srv,
                "serverClockOffsetMs": next_offset,
                "verifiedAt": ts,
                "cacheExpiresAt": 0,
                "lastVerifyOk": False,
                "lastReason": "EXPIRED",
                "lastError": format_status_message("EXPIRED"),
            }

        rem_captcha = max(0, prev["pendingCaptchaDelta"] - sent_captcha)
        rem_hddt = max(0, prev["pendingHddtDelta"] - sent_hddt)
        rem_hoso = max(0, prev["pendingHosoDelta"] - sent_hoso)
        rem_pending = max(0, prev["pendingUsageDelta"] - sent_delta, rem_captcha + rem_hddt + rem_hoso)

        return {
            **prev,
            "licenseKey": license_key,
            "licenseApiUrl": license_api_url,
            "userName": str(srv.get("userName") or prev["userName"] or ""),
            "status": "ACTIVE",
            "expiresAt": expires_at,
            "maxDevices": max(1, _safe_int(srv.get("maxDevices"), 1)),
            "deviceCount": max(1, _safe_int(srv.get("deviceCount"), 1)),
            "maxMst": max(0, _safe_int(srv.get("maxMst"), 0)) if "maxMst" in srv else prev["maxMst"],
            "mstList": normalize_mst_list(srv.get("mstList")) if "mstList" in srv else prev["mstList"],
            "deviceLabels": (
                [str(s or "").strip() for s in srv["deviceLabels"] if str(s or "").strip()]
                if isinstance(srv.get("deviceLabels"), list)
                else prev["deviceLabels"]
            ),
            "dailyLimit": max(0, _safe_int(srv.get("dailyLimit"), 0)),
            "baseUsedToday": max(0, _safe_int(srv.get("usedToday"), 0)),
            "usedDate": str(srv.get("usedDate") or today),
            "totalSolved": max(0, _safe_int(srv.get("totalSolved"), 0)),
            "captchaCount": (
                max(0, _safe_int(srv.get("captchaCount"), 0))
                if "captchaCount" in srv
                else prev["captchaCount"]
            ),
            "hddtCount": (
                max(0, _safe_int(srv.get("hddtCount"), 0)) if "hddtCount" in srv else prev["hddtCount"]
            ),
            "hosoCount": (
                max(0, _safe_int(srv.get("hosoCount"), 0)) if "hosoCount" in srv else prev["hosoCount"]
            ),
            "pendingUsageDelta": rem_pending,
            "pendingCaptchaDelta": rem_captcha,
            "pendingHddtDelta": rem_hddt,
            "pendingHosoDelta": rem_hoso,
            "verifiedAt": ts,
            "cacheExpiresAt": 0 if clock_drifted else ts + LICENSE_CACHE_TTL_MS,
            "lastSeenMs": next_last_seen,
            "lastServerNowMs": next_last_srv,
            "serverClockOffsetMs": next_offset,
            "lastVerifyOk": True,
            "lastError": "",
            "lastReason": "ACTIVE",
        }

    if srv.get("networkError"):
        clock = detect_clock_anomaly(prev, ts)
        within_grace = (
            not clock["tampered"]
            and prev["lastVerifyOk"]
            and prev["licenseKey"] == license_key
            and (ts - prev["verifiedAt"]) < MAX_OFFLINE_GRACE_MS
            and not is_expired_date(prev["expiresAt"], today)
        )
        if within_grace:
            return {
                **prev,
                "licenseKey": license_key,
                "licenseApiUrl": license_api_url,
                "lastSeenMs": next_last_seen,
                "cacheExpiresAt": ts + GRACE_RETRY_TTL_MS,
                "lastError": str(
                    srv.get("message") or "Tạm mất kết nối Google Sheets (đang dùng bộ nhớ đệm)"
                ),
            }
        return {
            **prev,
            "licenseKey": license_key,
            "licenseApiUrl": license_api_url,
            "lastSeenMs": next_last_seen,
            "lastVerifyOk": False,
            "status": "ERROR",
            "lastReason": "NETWORK_ERROR",
            "lastError": str(srv.get("message") or "Không kết nối được Google Apps Script."),
            "cacheExpiresAt": 0,
        }

    reason = str(srv.get("reason") or "ERROR").upper()
    if reason == "MST_LIMIT":
        return {
            **prev,
            "licenseKey": license_key,
            "licenseApiUrl": license_api_url,
            "maxMst": max(0, _safe_int(srv.get("maxMst"), 0)) if "maxMst" in srv else prev["maxMst"],
            "mstList": normalize_mst_list(srv.get("mstList")) if "mstList" in srv else prev["mstList"],
            "lastSeenMs": next_last_seen,
            "lastServerNowMs": next_last_srv,
            "serverClockOffsetMs": next_offset,
            "verifiedAt": ts,
        }

    msg = str(srv.get("message") or format_status_message(reason))
    return {
        **prev,
        "licenseKey": license_key,
        "licenseApiUrl": license_api_url,
        "userName": str(srv.get("userName") or prev["userName"] or ""),
        "status": reason,
        "expiresAt": str(srv.get("expiresAt") or prev["expiresAt"] or ""),
        "maxDevices": max(1, _safe_int(srv.get("maxDevices"), prev["maxDevices"] or 1)),
        "deviceCount": max(0, _safe_int(srv.get("deviceCount"), prev["deviceCount"])),
        "maxMst": max(0, _safe_int(srv.get("maxMst"), 0)) if "maxMst" in srv else prev["maxMst"],
        "mstList": normalize_mst_list(srv.get("mstList")) if "mstList" in srv else prev["mstList"],
        "dailyLimit": max(0, _safe_int(srv.get("dailyLimit"), prev["dailyLimit"])),
        "baseUsedToday": max(0, _safe_int(srv.get("usedToday"), prev["baseUsedToday"])),
        "usedDate": str(srv.get("usedDate") or prev["usedDate"] or today),
        "lastSeenMs": next_last_seen,
        "lastServerNowMs": next_last_srv,
        "serverClockOffsetMs": next_offset,
        "lastVerifyOk": reason == "DAILY_LIMIT",
        "verifiedAt": ts,
        "cacheExpiresAt": ts + (LICENSE_CACHE_TTL_MS if (reason == "DAILY_LIMIT" and not clock_drifted) else 0),
        "lastReason": reason,
        "lastError": msg,
    }


def increment_pending_usage(
    raw_state: dict[str, Any] | None,
    amount: int = 1,
    current_ms: int | None = None,
    feature: str = "hddt",
) -> dict[str, Any]:
    ts = now_ms() if current_ms is None else int(current_ms)
    state = normalize_license_state(raw_state)
    effective_now = max(ts, state["lastSeenMs"], state["lastServerNowMs"])
    today = get_today_date_key(effective_now)
    inc = max(1, _safe_int(amount, 1))
    kind = feature if feature in ("captcha", "hddt", "hoso") else "hddt"

    next_captcha = state["pendingCaptchaDelta"] + (inc if kind == "captcha" else 0)
    next_hddt = state["pendingHddtDelta"] + (inc if kind == "hddt" else 0)
    next_hoso = state["pendingHosoDelta"] + (inc if kind == "hoso" else 0)
    next_total = state["pendingUsageDelta"] + inc
    next_last_seen = max(state["lastSeenMs"], ts)

    if state["usedDate"] and state["usedDate"] != today:
        return {
            **state,
            "baseUsedToday": 0,
            "usedDate": today,
            "lastSeenMs": next_last_seen,
            "pendingUsageDelta": next_total,
            "pendingCaptchaDelta": next_captcha,
            "pendingHddtDelta": next_hddt,
            "pendingHosoDelta": next_hoso,
        }
    return {
        **state,
        "usedDate": state["usedDate"] or today,
        "lastSeenMs": next_last_seen,
        "pendingUsageDelta": next_total,
        "pendingCaptchaDelta": next_captcha,
        "pendingHddtDelta": next_hddt,
        "pendingHosoDelta": next_hoso,
    }


class LicenseManager:
    """Điều phối xác thực & lưu trữ bản quyền thật qua Google Apps Script + SQLite."""

    def __init__(self, db: Any, hardcoded_api_url: str = HARDCODED_LICENSE_API_URL) -> None:
        self._db = db
        self._hardcoded_api_url = normalize_license_api_url(hardcoded_api_url)
        self._hw_cache: dict[str, Any] | None = None

    def get_device_info(self) -> dict[str, Any]:
        if self._hw_cache is None:
            raw_hw = collect_local_hardware_info()
            fp = compute_hardware_fingerprint(raw_hw)
            self._hw_cache = {
                "deviceId": fp.deviceId,
                "deviceLabel": fp.deviceLabel,
                "profile": fp.profile.to_dict(),
                "raw": raw_hw,
            }
        return self._hw_cache

    def load_state(self) -> dict[str, Any]:
        raw = self._db.get_license_state()
        return normalize_license_state(raw, self._hardcoded_api_url)

    def save_state(self, state: dict[str, Any]) -> dict[str, Any]:
        ts = now_ms()
        high_water = max(
            _safe_int(state.get("lastSeenMs"), 0),
            _safe_int(state.get("lastServerNowMs"), 0),
            ts,
        )
        merged = {
            **state,
            "licenseApiUrl": resolve_effective_api_url(
                "", str(state.get("licenseApiUrl") or ""), self._hardcoded_api_url
            ),
            "lastSeenMs": high_water,
        }
        self._db.save_license_state(merged)
        return merged

    def post_apps_script(self, api_url: str, payload: dict[str, Any]) -> dict[str, Any]:
        clean_url = resolve_effective_api_url(api_url, "", self._hardcoded_api_url)
        if not is_valid_apps_script_url(clean_url):
            return {
                "ok": False,
                "reason": "NO_API_URL",
                "message": "URL Google Apps Script chưa đúng định dạng https://script.google.com/macros/s/.../exec",
            }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            clean_url,
            data=body,
            headers={"Content-Type": "text/plain;charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            data = json.loads(text)
            if not isinstance(data, dict):
                return {
                    "ok": False,
                    "networkError": True,
                    "message": "Google Apps Script trả về dữ liệu không hợp lệ (kiểm tra quyền Deploy: Anyone).",
                }
            return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            return {
                "ok": False,
                "networkError": True,
                "message": "Không kết nối được Google Sheets (kiểm tra Internet hoặc URL Apps Script).",
            }

    def get_status(self) -> dict[str, Any]:
        dev = self.get_device_info()
        state = self.load_state()
        evaluation = evaluate_local_license(state)
        return {
            "ok": True,
            "deviceId": dev["deviceId"],
            "deviceLabel": dev["deviceLabel"],
            "profile": dev["profile"],
            "license": state,
            "evaluation": evaluation,
            "defaultApiUrl": self._hardcoded_api_url,
            "apiUrlLocked": bool(self._hardcoded_api_url),
        }

    def refresh_if_needed(
        self,
        *,
        force: bool = False,
        license_key: str = "",
        license_api_url: str = "",
        mst: str = "",
    ) -> dict[str, Any]:
        current = self.load_state()
        clean_key = normalize_license_key(license_key or current["licenseKey"])
        clean_url = resolve_effective_api_url(license_api_url, current["licenseApiUrl"], self._hardcoded_api_url)
        clean_mst = normalize_mst(mst)
        local_eval = evaluate_local_license(current)

        if not force and not clean_mst and not local_eval["needsRefresh"]:
            return {**self.get_status(), "ok": local_eval["unlocked"], "serverRes": None}

        if not clean_key or not clean_url:
            updated = (
                {**current, "licenseKey": clean_key, "lastError": "Chưa nhập URL Google Apps Script."}
                if (clean_key and not clean_url)
                else current
            )
            ev = evaluate_local_license(updated)
            dev = self.get_device_info()
            return {
                "ok": ev["unlocked"],
                "deviceId": dev["deviceId"],
                "deviceLabel": dev["deviceLabel"],
                "profile": dev["profile"],
                "license": updated,
                "evaluation": ev,
                "defaultApiUrl": self._hardcoded_api_url,
                "apiUrlLocked": bool(self._hardcoded_api_url),
                "message": ev["message"],
                "serverRes": None,
            }

        dev = self.get_device_info()
        same_key = current["licenseKey"] == clean_key
        sent_captcha = max(0, current["pendingCaptchaDelta"]) if same_key else 0
        sent_hddt = max(0, current["pendingHddtDelta"]) if same_key else 0
        sent_hoso = max(0, current["pendingHosoDelta"]) if same_key else 0
        sent_delta = max(current["pendingUsageDelta"], sent_captcha + sent_hddt + sent_hoso) if same_key else 0

        payload: dict[str, Any] = {
            "action": "verify",
            "licenseKey": clean_key,
            "deviceId": dev["deviceId"],
            "deviceLabel": dev["deviceLabel"],
            "delta": sent_delta,
            "captchaDelta": sent_captcha,
            "hddtDelta": sent_hddt,
            "hosoDelta": sent_hoso,
        }
        if clean_mst:
            payload["mst"] = clean_mst

        server_res = self.post_apps_script(clean_url, payload)
        next_state = apply_server_verify_result(
            current,
            server_res,
            {
                "licenseKey": clean_key,
                "licenseApiUrl": clean_url,
                "hardcodedApiUrl": self._hardcoded_api_url,
                "deviceId": dev["deviceId"],
                "sentDelta": sent_delta,
                "sentCaptchaDelta": sent_captcha,
                "sentHddtDelta": sent_hddt,
                "sentHosoDelta": sent_hoso,
                "nowMs": now_ms(),
            },
        )
        saved = self.save_state(next_state)
        ev = evaluate_local_license(saved)
        return {
            "ok": ev["unlocked"],
            "deviceId": dev["deviceId"],
            "deviceLabel": dev["deviceLabel"],
            "profile": dev["profile"],
            "license": saved,
            "evaluation": ev,
            "defaultApiUrl": self._hardcoded_api_url,
            "apiUrlLocked": bool(self._hardcoded_api_url),
            "message": "Kích hoạt thành công!" if ev["unlocked"] else ev["message"],
            "serverRes": server_res,
        }

    def deactivate(self) -> dict[str, Any]:
        """Đăng xuất key cục bộ (đồng bộ nốt delta đang chờ, KHÔNG xóa deviceId khỏi Google Sheets)."""
        current = self.load_state()
        dev = self.get_device_info()
        effective_url = resolve_effective_api_url("", current["licenseApiUrl"], self._hardcoded_api_url)
        if current["licenseKey"] and effective_url:
            self.post_apps_script(
                effective_url,
                {
                    "action": "deactivate",
                    "licenseKey": current["licenseKey"],
                    "deviceId": dev["deviceId"],
                    "deviceLabel": dev["deviceLabel"],
                    "delta": max(0, current["pendingUsageDelta"]),
                    "captchaDelta": max(0, current["pendingCaptchaDelta"]),
                    "hddtDelta": max(0, current["pendingHddtDelta"]),
                    "hosoDelta": max(0, current["pendingHosoDelta"]),
                },
            )
        reset = create_empty_license_state(
            self._hardcoded_api_url or effective_url,
            max(current["lastSeenMs"], now_ms()),
        )
        saved = self.save_state(reset)
        ev = evaluate_local_license(saved)
        return {
            "ok": True,
            "deviceId": dev["deviceId"],
            "deviceLabel": dev["deviceLabel"],
            "profile": dev["profile"],
            "license": saved,
            "evaluation": ev,
            "defaultApiUrl": self._hardcoded_api_url,
            "apiUrlLocked": bool(self._hardcoded_api_url),
        }

    def check_and_bind_mst(self, raw_mst: str) -> dict[str, Any]:
        status = self.get_status()
        if not status["evaluation"]["unlocked"]:
            refreshed = self.refresh_if_needed(force=bool(status["evaluation"].get("clockTampered")))
            if not refreshed["evaluation"]["unlocked"]:
                return {
                    "ok": False,
                    "locked": True,
                    "reason": refreshed["evaluation"]["reason"],
                    "message": refreshed["evaluation"]["message"],
                }
            state = refreshed["license"]
        else:
            state = status["license"]

        mst = normalize_mst(raw_mst)
        if not mst:
            return {"ok": True, "mst": "", "maxMst": state["maxMst"], "mstList": state["mstList"]}

        local_check = check_mst_access(state, mst)
        if local_check["allowed"] and not local_check["needsRegister"]:
            return {"ok": True, "mst": mst, "maxMst": state["maxMst"], "mstList": state["mstList"]}

        res = self.refresh_if_needed(force=True, mst=mst)
        srv = res.get("serverRes") or {}
        if srv.get("ok") is True:
            return {
                "ok": True,
                "mst": mst,
                "maxMst": res["license"]["maxMst"],
                "mstList": res["license"]["mstList"],
            }
        if srv.get("reason") == "MST_LIMIT":
            bound = srv.get("mstList") if isinstance(srv.get("mstList"), list) else res["license"]["mstList"]
            max_mst = _safe_int(srv.get("maxMst"), res["license"]["maxMst"])
            return {
                "ok": False,
                "reason": "MST_LIMIT",
                "mst": mst,
                "maxMst": max_mst,
                "mstList": bound,
                "message": srv.get("message")
                or f"Mã kích hoạt chỉ cho phép tối đa {max_mst} MST. Đã gắn: {', '.join(bound)}.",
            }
        if srv.get("networkError") and local_check["allowed"]:
            return {"ok": True, "mst": mst, "maxMst": state["maxMst"], "mstList": state["mstList"]}
        return {
            "ok": False,
            "reason": srv.get("reason") or res["evaluation"]["reason"],
            "mst": mst,
            "message": srv.get("message") or res["evaluation"]["message"],
        }

    def check_mst_allowed(self, raw_mst: str, feature: str = "hddt") -> dict[str, Any]:
        """Kiểm tra quyền dùng MST theo bản quyền Google Sheets (dùng chung cho cả HĐĐT và Hồ sơ thuế)."""
        _ = feature
        return self.check_and_bind_mst(raw_mst)

    def record_usage(self, feature: str = "hddt", amount: int = 1) -> dict[str, Any]:
        current = self.load_state()
        if not current["licenseKey"] or not current["lastVerifyOk"]:
            return current
        updated = increment_pending_usage(current, amount, now_ms(), feature)
        saved = self.save_state(updated)
        if saved["pendingUsageDelta"] >= USAGE_SYNC_BATCH_SIZE:
            self.refresh_if_needed(force=True)
        return saved
