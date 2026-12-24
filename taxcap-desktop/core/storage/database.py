"""Kho lưu trữ SQLite cục bộ (chế độ WAL) cho TaxCap Desktop.

Các bảng cốt lõi:
1. `companies`: Kho công ty Multi-MST, mật khẩu HDDT & DVC lưu dạng BLOB mã hóa DPAPI
   (tuyệt đối không trả mật khẩu plain-text ra UI).
2. `invoices_cache`: Bộ nhớ đệm hóa đơn cho đồng bộ thông minh 2 bước (phát hiện hóa đơn
   đổi `tthai` / `ttxly` như Bị hủy, Bị thay thế, Bị điều chỉnh + kết quả soi lệch 3 màu).
3. `bhp_cache`: Cache 24h danh sách Doanh nghiệp rủi ro / hóa đơn bất hợp pháp (`illegalCheck`).
4. `license_state`: Trạng thái bản quyền đồng bộ Google Sheets & mốc chống tua đồng hồ `lastSeenMs`.
5. `app_settings`: Cài đặt cục bộ (thư mục xuất file, đường dẫn ONNX, tỷ lệ in PDF 53%/Auto-Fit...).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.config import DEFAULT_APP_SETTINGS, get_database_path, get_profiles_root_dir
from core.license.manager import normalize_mst
from core.storage.dpapi import DPAPICipher


class TaxCapDatabase:
    """Lớp truy cập SQLite an toàn đa luồng với truy vấn tham số hóa 100%."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        cipher: DPAPICipher | None = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else get_database_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.cipher = cipher or DPAPICipher()
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS companies (
                    mst TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    entity_type TEXT NOT NULL DEFAULT 'DN',
                    hddt_username TEXT NOT NULL DEFAULT '',
                    hddt_password_enc BLOB,
                    dvc_username TEXT NOT NULL DEFAULT '',
                    dvc_password_enc BLOB,
                    webview_profile_dir TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    last_sync_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS invoices_cache (
                    mst_cty TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    form TEXT NOT NULL,
                    invoice_id TEXT NOT NULL,
                    khmshdon TEXT NOT NULL DEFAULT '',
                    khhdon TEXT NOT NULL DEFAULT '',
                    shdon TEXT NOT NULL DEFAULT '',
                    tdlap TEXT NOT NULL DEFAULT '',
                    partner_mst TEXT NOT NULL DEFAULT '',
                    partner_name TEXT NOT NULL DEFAULT '',
                    tgtcthue REAL NOT NULL DEFAULT 0,
                    tgtthue REAL NOT NULL DEFAULT 0,
                    tgtttbso REAL NOT NULL DEFAULT 0,
                    tthai INTEGER NOT NULL DEFAULT 0,
                    ttxly INTEGER NOT NULL DEFAULT 0,
                    risk_level TEXT NOT NULL DEFAULT 'green',
                    risk_reasons_json TEXT NOT NULL DEFAULT '[]',
                    xml_path TEXT NOT NULL DEFAULT '',
                    html_path TEXT NOT NULL DEFAULT '',
                    pdf_path TEXT NOT NULL DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    synced_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (mst_cty, kind, form, invoice_id)
                );

                CREATE INDEX IF NOT EXISTS idx_invoices_mst_kind_date
                    ON invoices_cache (mst_cty, kind, tdlap);

                CREATE TABLE IF NOT EXISTS bhp_cache (
                    cache_key TEXT PRIMARY KEY,
                    signature TEXT NOT NULL DEFAULT '',
                    checked_at INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS hoso_cache (
                    mst_cty TEXT NOT NULL,
                    source TEXT NOT NULL,
                    ma_ho_so TEXT NOT NULL,
                    ma_giao_dich TEXT NOT NULL DEFAULT '',
                    loai TEXT NOT NULL DEFAULT '',
                    to_khai TEXT NOT NULL DEFAULT '',
                    ma_to_khai TEXT NOT NULL DEFAULT '',
                    ky_tinh_thue TEXT NOT NULL DEFAULT '',
                    ngay_nop TEXT NOT NULL DEFAULT '',
                    trang_thai TEXT NOT NULL DEFAULT '',
                    page_num INTEGER NOT NULL DEFAULT 1,
                    hoso_files_json TEXT NOT NULL DEFAULT '[]',
                    thongbao_files_json TEXT NOT NULL DEFAULT '[]',
                    synced_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (mst_cty, source, ma_ho_so)
                );

                CREATE INDEX IF NOT EXISTS idx_hoso_mst_source_date
                    ON hoso_cache (mst_cty, source, ngay_nop);

                CREATE TABLE IF NOT EXISTS license_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    updated_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL DEFAULT 'null',
                    updated_at INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    # ------------------------------------------------------------------
    # Kho công ty Multi-MST (mật khẩu mã hóa DPAPI)
    # ------------------------------------------------------------------

    def list_companies(self) -> list[dict[str, Any]]:
        """Trả về danh sách công ty cho giao diện (TUYỆT ĐỐI không lộ mật khẩu gốc)."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT mst, name, entity_type, hddt_username,
                       CASE WHEN hddt_password_enc IS NOT NULL AND length(hddt_password_enc) > 0 THEN 1 ELSE 0 END AS has_hddt_password,
                       dvc_username,
                       CASE WHEN dvc_password_enc IS NOT NULL AND length(dvc_password_enc) > 0 THEN 1 ELSE 0 END AS has_dvc_password,
                       webview_profile_dir, notes, last_sync_at, created_at, updated_at
                FROM companies
                ORDER BY updated_at DESC, mst ASC
                """
            ).fetchall()
            return [
                {
                    "mst": row["mst"],
                    "name": row["name"],
                    "entityType": row["entity_type"],
                    "hddtUsername": row["hddt_username"],
                    "hasHddtPassword": bool(row["has_hddt_password"]),
                    "dvcUsername": row["dvc_username"],
                    "hasDvcPassword": bool(row["has_dvc_password"]),
                    "webviewProfileDir": row["webview_profile_dir"],
                    "notes": row["notes"],
                    "lastSyncAt": row["last_sync_at"],
                    "createdAt": row["created_at"],
                    "updatedAt": row["updated_at"],
                }
                for row in rows
            ]

    def upsert_company(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Thêm hoặc cập nhật công ty; chỉ ghi đè mật khẩu mã hóa khi người dùng nhập mật khẩu mới."""
        raw_mst = str(payload.get("mst") or "").strip()
        mst = normalize_mst(raw_mst)
        if not mst:
            raise ValueError("Mã số thuế không hợp lệ (phải gồm 10 số hoặc 13 số dạng xxxxxxxxxx-xxx).")

        name = str(payload.get("name") or "").strip()
        entity_type = "HKD" if str(payload.get("entityType") or "DN").upper() == "HKD" else "DN"
        hddt_user = str(payload.get("hddtUsername") or mst).strip()
        dvc_user = str(payload.get("dvcUsername") or f"{mst}-ql").strip()
        notes = str(payload.get("notes") or "").strip()
        now = int(time.time() * 1000)

        profile_dir = str(payload.get("webviewProfileDir") or "").strip()
        if not profile_dir:
            profile_dir = str(get_profiles_root_dir() / mst.replace("-", "_"))

        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT hddt_password_enc, dvc_password_enc, created_at, last_sync_at FROM companies WHERE mst = ?",
                (mst,),
            ).fetchone()

            new_hddt_pwd = payload.get("hddtPassword")
            if new_hddt_pwd is not None and str(new_hddt_pwd) != "":
                hddt_pwd_enc = self.cipher.encrypt(str(new_hddt_pwd))
            elif payload.get("clearHddtPassword"):
                hddt_pwd_enc = b""
            else:
                hddt_pwd_enc = existing["hddt_password_enc"] if existing else b""

            new_dvc_pwd = payload.get("dvcPassword")
            if new_dvc_pwd is not None and str(new_dvc_pwd) != "":
                dvc_pwd_enc = self.cipher.encrypt(str(new_dvc_pwd))
            elif payload.get("clearDvcPassword"):
                dvc_pwd_enc = b""
            else:
                dvc_pwd_enc = existing["dvc_password_enc"] if existing else b""

            created_at = existing["created_at"] if existing else now
            last_sync_at = existing["last_sync_at"] if existing else 0

            conn.execute(
                """
                INSERT INTO companies (
                    mst, name, entity_type, hddt_username, hddt_password_enc,
                    dvc_username, dvc_password_enc, webview_profile_dir,
                    notes, last_sync_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(mst) DO UPDATE SET
                    name = excluded.name,
                    entity_type = excluded.entity_type,
                    hddt_username = excluded.hddt_username,
                    hddt_password_enc = excluded.hddt_password_enc,
                    dvc_username = excluded.dvc_username,
                    dvc_password_enc = excluded.dvc_password_enc,
                    webview_profile_dir = excluded.webview_profile_dir,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    mst,
                    name,
                    entity_type,
                    hddt_user,
                    hddt_pwd_enc,
                    dvc_user,
                    dvc_pwd_enc,
                    profile_dir,
                    notes,
                    last_sync_at,
                    created_at,
                    now,
                ),
            )

        return {
            "mst": mst,
            "name": name,
            "entityType": entity_type,
            "hddtUsername": hddt_user,
            "hasHddtPassword": bool(hddt_pwd_enc),
            "dvcUsername": dvc_user,
            "hasDvcPassword": bool(dvc_pwd_enc),
            "webviewProfileDir": profile_dir,
            "notes": notes,
            "lastSyncAt": last_sync_at,
            "createdAt": created_at,
            "updatedAt": now,
        }

    def get_company_credentials(self, raw_mst: str) -> dict[str, str] | None:
        """Giải mã mật khẩu chỉ dành riêng cho lõi đăng nhập Python nội bộ (không gửi ra UI)."""
        mst = normalize_mst(raw_mst)
        if not mst:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT mst, name, hddt_username, hddt_password_enc,
                       dvc_username, dvc_password_enc, webview_profile_dir
                FROM companies WHERE mst = ?
                """,
                (mst,),
            ).fetchone()
            if not row:
                return None
            return {
                "mst": row["mst"],
                "name": row["name"],
                "hddtUsername": row["hddt_username"],
                "hddtPassword": self.cipher.decrypt(row["hddt_password_enc"]),
                "dvcUsername": row["dvc_username"],
                "dvcPassword": self.cipher.decrypt(row["dvc_password_enc"]),
                "webviewProfileDir": row["webview_profile_dir"],
            }

    def delete_company(self, raw_mst: str) -> bool:
        mst = normalize_mst(raw_mst)
        if not mst:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM companies WHERE mst = ?", (mst,))
            return cur.rowcount > 0

    def mark_company_synced(self, raw_mst: str, synced_at: int | None = None) -> None:
        mst = normalize_mst(raw_mst)
        if not mst:
            return
        ts = synced_at or int(time.time() * 1000)
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE companies SET last_sync_at = ? WHERE mst = ?", (ts, mst))

    # ------------------------------------------------------------------
    # Bộ nhớ đệm hóa đơn cho Đồng bộ thông minh 2 bước
    # ------------------------------------------------------------------

    def upsert_invoices(self, records: list[dict[str, Any]]) -> dict[str, int]:
        """Lưu metadata hóa đơn và phát hiện bản ghi thay đổi trạng thái `tthai` / `ttxly`."""
        inserted = 0
        status_changed = 0
        unchanged = 0
        now = int(time.time() * 1000)

        with self._lock, self._connect() as conn:
            for rec in records:
                mst_cty = normalize_mst(rec.get("mst_cty") or rec.get("mstCty") or "")
                kind = str(rec.get("kind") or "purchase")
                form = str(rec.get("form") or "hddt")
                inv_id = str(rec.get("invoice_id") or rec.get("id") or "").strip()
                if not mst_cty or not inv_id:
                    continue

                prev = conn.execute(
                    """
                    SELECT tthai, ttxly, xml_path, html_path, pdf_path
                    FROM invoices_cache
                    WHERE mst_cty = ? AND kind = ? AND form = ? AND invoice_id = ?
                    """,
                    (mst_cty, kind, form, inv_id),
                ).fetchone()

                next_tthai = int(rec.get("tthai") or 0)
                next_ttxly = int(rec.get("ttxly") or 0)
                risk_level = str(rec.get("risk_level") or rec.get("riskLevel") or "green")
                risk_reasons = rec.get("risk_reasons") or rec.get("riskReasons") or []

                if prev is None:
                    inserted += 1
                elif prev["tthai"] != next_tthai or prev["ttxly"] != next_ttxly:
                    status_changed += 1
                    # Nếu hóa đơn chuyển sang Bị hủy/Bị thay thế/Bị điều chỉnh -> tự nâng cờ đỏ
                    if next_tthai in (3, 4, 6):
                        risk_level = "red"
                        msg = f"Trạng thái hóa đơn thay đổi (tthai: {prev['tthai']} -> {next_tthai})"
                        if msg not in risk_reasons:
                            risk_reasons = [*risk_reasons, msg]
                else:
                    unchanged += 1

                conn.execute(
                    """
                    INSERT INTO invoices_cache (
                        mst_cty, kind, form, invoice_id, khmshdon, khhdon, shdon, tdlap,
                        partner_mst, partner_name, tgtcthue, tgtthue, tgtttbso,
                        tthai, ttxly, risk_level, risk_reasons_json,
                        xml_path, html_path, pdf_path, meta_json, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(mst_cty, kind, form, invoice_id) DO UPDATE SET
                        khmshdon = excluded.khmshdon,
                        khhdon = excluded.khhdon,
                        shdon = excluded.shdon,
                        tdlap = excluded.tdlap,
                        partner_mst = excluded.partner_mst,
                        partner_name = excluded.partner_name,
                        tgtcthue = excluded.tgtcthue,
                        tgtthue = excluded.tgtthue,
                        tgtttbso = excluded.tgtttbso,
                        tthai = excluded.tthai,
                        ttxly = excluded.ttxly,
                        risk_level = excluded.risk_level,
                        risk_reasons_json = excluded.risk_reasons_json,
                        xml_path = CASE WHEN excluded.xml_path != '' THEN excluded.xml_path ELSE invoices_cache.xml_path END,
                        html_path = CASE WHEN excluded.html_path != '' THEN excluded.html_path ELSE invoices_cache.html_path END,
                        pdf_path = CASE WHEN excluded.pdf_path != '' THEN excluded.pdf_path ELSE invoices_cache.pdf_path END,
                        meta_json = excluded.meta_json,
                        synced_at = excluded.synced_at
                    """,
                    (
                        mst_cty,
                        kind,
                        form,
                        inv_id,
                        str(rec.get("khmshdon") or ""),
                        str(rec.get("khhdon") or ""),
                        str(rec.get("shdon") or ""),
                        str(rec.get("tdlap") or ""),
                        str(rec.get("partner_mst") or rec.get("partnerMst") or ""),
                        str(rec.get("partner_name") or rec.get("partnerName") or ""),
                        float(rec.get("tgtcthue") or 0),
                        float(rec.get("tgtthue") or 0),
                        float(rec.get("tgtttbso") or 0),
                        next_tthai,
                        next_ttxly,
                        risk_level,
                        json.dumps(risk_reasons, ensure_ascii=False),
                        str(rec.get("xml_path") or ""),
                        str(rec.get("html_path") or ""),
                        str(rec.get("pdf_path") or ""),
                        json.dumps(rec.get("meta") or {}, ensure_ascii=False),
                        now,
                    ),
                )

        return {"inserted": inserted, "statusChanged": status_changed, "unchanged": unchanged}

    def list_invoices(
        self,
        *,
        mst_cty: str = "",
        kind: str = "",
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if mst_cty:
            norm = normalize_mst(mst_cty)
            if norm:
                clauses.append("mst_cty = ?")
                params.append(norm)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 50000)))

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM invoices_cache
                {where_sql}
                ORDER BY tdlap DESC, shdon DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    reasons = json.loads(r["risk_reasons_json"] or "[]")
                except json.JSONDecodeError:
                    reasons = []
                out.append(
                    {
                        "id": r["invoice_id"],
                        "mstCty": r["mst_cty"],
                        "kind": r["kind"],
                        "form": r["form"],
                        "khmshdon": r["khmshdon"],
                        "khhdon": r["khhdon"],
                        "shdon": r["shdon"],
                        "tdlap": r["tdlap"],
                        "partnerMst": r["partner_mst"],
                        "partnerName": r["partner_name"],
                        "tgtcthue": r["tgtcthue"],
                        "tgtthue": r["tgtthue"],
                        "tgtttbso": r["tgtttbso"],
                        "tthai": r["tthai"],
                        "ttxly": r["ttxly"],
                        "riskLevel": r["risk_level"],
                        "riskReasons": reasons,
                        "xmlPath": r["xml_path"],
                        "htmlPath": r["html_path"],
                        "pdfPath": r["pdf_path"],
                        "syncedAt": r["synced_at"],
                    }
                )
            return out

    def get_cached_invoice_map(
        self,
        mst_cty: str,
        *,
        kind: str = "",
        form: str = "",
    ) -> dict[str, dict[str, Any]]:
        """Trả ánh xạ `invoice_id -> metadata` phục vụ đồng bộ thông minh 2 bước."""
        norm = normalize_mst(mst_cty)
        if not norm:
            return {}
        clauses = ["mst_cty = ?"]
        params: list[Any] = [norm]
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if form:
            clauses.append("form = ?")
            params.append(form)

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT invoice_id, kind, form, tthai, ttxly, xml_path, html_path, pdf_path, meta_json, synced_at
                FROM invoices_cache
                WHERE {' AND '.join(clauses)}
                """,
                params,
            ).fetchall()
            result: dict[str, dict[str, Any]] = {}
            for r in rows:
                try:
                    meta = json.loads(r["meta_json"] or "{}")
                except json.JSONDecodeError:
                    meta = {}
                result[str(r["invoice_id"])] = {
                    "invoice_id": str(r["invoice_id"]),
                    "kind": str(r["kind"]),
                    "form": str(r["form"]),
                    "tthai": int(r["tthai"] or 0),
                    "ttxly": int(r["ttxly"] or 0),
                    "xml_path": str(r["xml_path"] or ""),
                    "html_path": str(r["html_path"] or ""),
                    "pdf_path": str(r["pdf_path"] or ""),
                    "meta": meta if isinstance(meta, dict) else {},
                    "synced_at": int(r["synced_at"] or 0),
                }
            return result

    # ------------------------------------------------------------------
    # Bộ nhớ đệm 24h danh sách Doanh nghiệp rủi ro / HĐ bất hợp pháp (BHP)
    # ------------------------------------------------------------------

    def get_bhp_cache(self, cache_key: str) -> dict[str, Any] | None:
        key = str(cache_key or "").strip()
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT signature, checked_at, payload_json FROM bhp_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if not row:
                return None
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            return {
                "cacheKey": key,
                "signature": str(row["signature"] or ""),
                "checkedAt": int(row["checked_at"] or 0),
                "payload": payload if isinstance(payload, dict) else {},
            }

    def save_bhp_cache(
        self,
        cache_key: str,
        *,
        signature: str,
        payload: dict[str, Any],
        checked_at: int | None = None,
    ) -> None:
        key = str(cache_key or "").strip()
        if not key:
            return
        ts = int(checked_at if checked_at is not None else time.time() * 1000)
        raw = json.dumps(payload or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bhp_cache (cache_key, signature, checked_at, payload_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    signature = excluded.signature,
                    checked_at = excluded.checked_at,
                    payload_json = excluded.payload_json
                """,
                (key, str(signature or ""), ts, raw),
            )

    # ------------------------------------------------------------------
    # Bộ nhớ đệm Hồ sơ thuế (DVC & Thuế điện tử)
    # ------------------------------------------------------------------

    def upsert_hoso_rows(self, mst_cty: str, rows: list[dict[str, Any]]) -> int:
        """Lưu danh sách hồ sơ thuế tra cứu / đã tải theo từng MST & nguồn (DVC/TĐT)."""
        norm = normalize_mst(mst_cty)
        if not norm or not rows:
            return 0
        now = int(time.time() * 1000)
        count = 0
        with self._lock, self._connect() as conn:
            for r in rows:
                source = str(r.get("source") or "dvc").strip().lower()
                ma_ho_so = str(r.get("maHoSo") or r.get("id") or "").strip()
                if not ma_ho_so:
                    continue
                ma_gd = str(r.get("maGiaoDich") or ma_ho_so).strip()
                hoso_files = r.get("hosoFiles")
                tb_files = r.get("thongbaoFiles")
                conn.execute(
                    """
                    INSERT INTO hoso_cache (
                        mst_cty, source, ma_ho_so, ma_giao_dich, loai,
                        to_khai, ma_to_khai, ky_tinh_thue, ngay_nop, trang_thai,
                        page_num, hoso_files_json, thongbao_files_json, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(mst_cty, source, ma_ho_so) DO UPDATE SET
                        ma_giao_dich = excluded.ma_giao_dich,
                        loai = excluded.loai,
                        to_khai = excluded.to_khai,
                        ma_to_khai = CASE WHEN excluded.ma_to_khai != '' THEN excluded.ma_to_khai ELSE hoso_cache.ma_to_khai END,
                        ky_tinh_thue = excluded.ky_tinh_thue,
                        ngay_nop = excluded.ngay_nop,
                        trang_thai = excluded.trang_thai,
                        page_num = excluded.page_num,
                        hoso_files_json = CASE WHEN excluded.hoso_files_json != '[]' THEN excluded.hoso_files_json ELSE hoso_cache.hoso_files_json END,
                        thongbao_files_json = CASE WHEN excluded.thongbao_files_json != '[]' THEN excluded.thongbao_files_json ELSE hoso_cache.thongbao_files_json END,
                        synced_at = excluded.synced_at
                    """,
                    (
                        norm,
                        source,
                        ma_ho_so,
                        ma_gd,
                        str(r.get("loai") or ""),
                        str(r.get("toKhai") or r.get("tenToKhai") or ""),
                        str(r.get("maToKhai") or ""),
                        str(r.get("kyTinhThue") or r.get("kyKeKhai") or ""),
                        str(r.get("ngayNop") or ""),
                        str(r.get("trangThai") or ""),
                        int(r.get("page") or 1),
                        json.dumps(hoso_files if isinstance(hoso_files, list) else [], ensure_ascii=False),
                        json.dumps(tb_files if isinstance(tb_files, list) else [], ensure_ascii=False),
                        now,
                    ),
                )
                count += 1
        return count

    def list_hoso_rows(
        self,
        *,
        mst_cty: str = "",
        source: str = "",
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if mst_cty:
            norm = normalize_mst(mst_cty)
            if norm:
                clauses.append("mst_cty = ?")
                params.append(norm)
        if source:
            clauses.append("source = ?")
            params.append(str(source).strip().lower())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 10000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM hoso_cache
                {where_sql}
                ORDER BY synced_at DESC, page_num ASC, ma_ho_so DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    hoso_files = json.loads(r["hoso_files_json"] or "[]")
                except json.JSONDecodeError:
                    hoso_files = []
                try:
                    tb_files = json.loads(r["thongbao_files_json"] or "[]")
                except json.JSONDecodeError:
                    tb_files = []
                out.append(
                    {
                        "id": r["ma_ho_so"],
                        "maHoSo": r["ma_ho_so"],
                        "maGiaoDich": r["ma_giao_dich"] or r["ma_ho_so"],
                        "loai": r["loai"],
                        "soThongBao": "",
                        "tenToKhai": r["to_khai"],
                        "toKhai": r["to_khai"],
                        "maToKhai": r["ma_to_khai"],
                        "kyKeKhai": r["ky_tinh_thue"],
                        "kyTinhThue": r["ky_tinh_thue"],
                        "ngayNop": r["ngay_nop"],
                        "trangThai": r["trang_thai"],
                        "source": r["source"],
                        "page": int(r["page_num"] or 1),
                        "hasThongBao": True,
                        "hosoFiles": hoso_files if isinstance(hoso_files, list) else [],
                        "thongbaoFiles": tb_files if isinstance(tb_files, list) else [],
                        "syncedAt": int(r["synced_at"] or 0),
                    }
                )
            return out

    # ------------------------------------------------------------------
    # Trạng thái Bản quyền & Cài đặt Ứng dụng
    # ------------------------------------------------------------------

    def get_license_state(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM license_state WHERE id = 1").fetchone()
            if not row:
                return None
            try:
                data = json.loads(row["payload_json"])
                return data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return None

    def save_license_state(self, state: dict[str, Any]) -> None:
        now = int(time.time() * 1000)
        raw = json.dumps(state, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO license_state (id, payload_json, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (raw, now),
            )

    def get_settings(self) -> dict[str, Any]:
        merged = dict(DEFAULT_APP_SETTINGS)
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
            for r in rows:
                try:
                    merged[r["key"]] = json.loads(r["value_json"])
                except json.JSONDecodeError:
                    pass
        return merged

    def save_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        now = int(time.time() * 1000)
        with self._lock, self._connect() as conn:
            for k, v in patch.items():
                if k not in DEFAULT_APP_SETTINGS:
                    continue
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (k, json.dumps(v, ensure_ascii=False), now),
                )
        return self.get_settings()
