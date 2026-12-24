"""Bộ điều phối hàng đợi Multi-MST (chạy tuần tự trên luồng nền, chịu lỗi từng công ty, dừng tức thì).

Đặc điểm bắt buộc:
- Không bao giờ khóa giao diện PyWebView: `start_async()` chạy trên Background Worker Thread.
- Cô lập lỗi tuyệt đối giữa các MST: công ty A sai mật khẩu, cần VNeID hoặc bị 403 sẽ được đánh dấu
  `status="attention"` ("Cần can thiệp") kèm lý do rõ ràng, rồi tự động chuyển sang công ty B, C...
- Hỗ trợ `stop_event` (`threading.Event`): bấm "Dừng ngay" sẽ ngắt sạch sẽ giữa các bước/công ty,
  đánh dấu các MST chưa chạy là `"stopped"` và bảo toàn 100% dữ liệu các MST đã hoàn tất.
- Thiết kế handler mở rộng (`company_task_handler`): Chặng 3 xác thực 3 lớp + kiểm tra bộ nhớ đệm SQLite;
  Chặng 4 & Chặng 5 chỉ cần cắm trực tiếp pipeline tải HĐĐT / PDF / Excel và Hồ sơ thuế vào đây.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from core.auth.auth_manager import AuthManager
from core.license.manager import normalize_mst
from core.storage.database import TaxCapDatabase

CompanyTaskHandler = Callable[
    [dict[str, Any], dict[str, Any], dict[str, Any], threading.Event],
    dict[str, Any],
]


@dataclass
class BatchItemState:
    mst: str
    name: str
    portal: str
    status: str = "queued"  # queued | running | done | attention | stopped
    layer: int = 0
    requires_webview: bool = False
    code: str = ""
    note: str = "Đang chờ trong hàng đợi"
    processed_count: int = 0
    started_at_ms: int = 0
    finished_at_ms: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mst": self.mst,
            "name": self.name,
            "portal": self.portal,
            "status": self.status,
            "layer": self.layer,
            "requiresWebview": self.requires_webview,
            "code": self.code,
            "note": self.note,
            "processedCount": self.processed_count,
            "startedAtMs": self.started_at_ms,
            "finishedAtMs": self.finished_at_ms,
            "extra": self.extra,
        }


class MultiMstQueueRunner:
    """Quản lý tiến trình chạy lô Multi-MST an toàn đa luồng."""

    def __init__(
        self,
        db: TaxCapDatabase,
        auth_manager: AuthManager,
        emit_event: Callable[[str, dict[str, Any]], None] | None = None,
        company_task_handler: CompanyTaskHandler | None = None,
    ) -> None:
        self.db = db
        self.auth = auth_manager
        self._emit = emit_event or (lambda _evt, _payload: None)
        self._task_handler = company_task_handler or self._default_stage3_handler

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._batch_id = ""
        self._portal = "hddt"
        self._items: list[BatchItemState] = []
        self._started_at_ms = 0
        self._finished_at_ms = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def request_stop(self) -> dict[str, Any]:
        """Đặt cờ dừng an toàn ngay lập tức cho tiến trình Multi-MST đang chạy."""
        self._stop_event.set()
        self._emit(
            "worker_stop_requested",
            {
                "batchId": self._batch_id,
                "message": "Đã nhận lệnh dừng tức thì — đang bảo toàn dữ liệu các MST đã xong...",
            },
        )
        return {"ok": True, "batchId": self._batch_id, "running": self.is_running()}

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            items_dict = [item.to_dict() for item in self._items]
            summary = self._compute_summary(self._items)
            return {
                "ok": True,
                "batchId": self._batch_id,
                "portal": self._portal,
                "running": self._running,
                "stopRequested": self._stop_event.is_set(),
                "total": len(self._items),
                "summary": summary,
                "items": items_dict,
                "startedAtMs": self._started_at_ms,
                "finishedAtMs": self._finished_at_ms,
            }

    @staticmethod
    def _compute_summary(items: list[BatchItemState]) -> dict[str, int]:
        counts = {"queued": 0, "running": 0, "done": 0, "attention": 0, "stopped": 0}
        for it in items:
            if it.status in counts:
                counts[it.status] += 1
        return counts

    def _prepare_batch(self, mst_list: list[str], portal: str) -> list[BatchItemState]:
        companies_by_mst = {c["mst"]: c for c in self.db.list_companies()}
        deduped: list[str] = []
        seen: set[str] = set()
        for raw in mst_list:
            norm = normalize_mst(raw)
            if norm and norm not in seen:
                seen.add(norm)
                deduped.append(norm)

        items: list[BatchItemState] = []
        for mst in deduped:
            comp = companies_by_mst.get(mst)
            name = comp["name"] if comp else mst
            items.append(
                BatchItemState(
                    mst=mst,
                    name=name,
                    portal=portal,
                    status="queued",
                    note="Đang chờ lượt xử lý",
                )
            )
        return items

    def start_async(
        self,
        mst_list: list[str],
        *,
        portal: str = "hddt",
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Khởi chạy hàng đợi Multi-MST trên luồng nền (không khóa UI PyWebView)."""
        norm_portal = str(portal or "hddt").strip().lower()
        with self._lock:
            if self._running:
                return {
                    "ok": False,
                    "code": "already_running",
                    "message": "Đang có một tiến trình Multi-MST khác đang chạy. Hãy bấm Dừng hoặc chờ hoàn tất.",
                    "snapshot": self.get_snapshot(),
                }
            items = self._prepare_batch(mst_list, norm_portal)
            if not items:
                return {
                    "ok": False,
                    "code": "empty_selection",
                    "message": "Chưa chọn công ty (MST) hợp lệ nào để chạy hàng đợi.",
                }
            self._stop_event.clear()
            self._running = True
            self._batch_id = f"batch_{uuid.uuid4().hex[:8]}"
            self._portal = norm_portal
            self._items = items
            self._started_at_ms = int(time.time() * 1000)
            self._finished_at_ms = 0
            opts = dict(options or {})

            self._thread = threading.Thread(
                target=self._run_loop,
                args=(opts,),
                name=f"TaxCapQueue-{self._batch_id}",
                daemon=True,
            )
            self._thread.start()
            return {
                "ok": True,
                "batchId": self._batch_id,
                "total": len(items),
                "snapshot": self.get_snapshot(),
                "message": f"Đã khởi chạy hàng đợi Multi-MST cho {len(items)} công ty.",
            }

    def run_sync(
        self,
        mst_list: list[str],
        *,
        portal: str = "hddt",
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Chạy đồng bộ trong luồng hiện tại (thuận tiện cho kiểm thử đơn vị và CLI)."""
        norm_portal = str(portal or "hddt").strip().lower()
        with self._lock:
            if self._running:
                return {"ok": False, "code": "already_running", "message": "Hàng đợi đang bận."}
            items = self._prepare_batch(mst_list, norm_portal)
            if not items:
                return {"ok": False, "code": "empty_selection", "message": "Danh sách MST rỗng."}
            self._stop_event.clear()
            self._running = True
            self._batch_id = f"batch_{uuid.uuid4().hex[:8]}"
            self._portal = norm_portal
            self._items = items
            self._started_at_ms = int(time.time() * 1000)
            self._finished_at_ms = 0

        self._run_loop(dict(options or {}))
        return self.get_snapshot()

    def _run_loop(self, options: dict[str, Any]) -> None:
        try:
            self._emit("batch_started", self.get_snapshot())
            companies_by_mst = {c["mst"]: c for c in self.db.list_companies()}

            for idx, item in enumerate(self._items):
                if self._stop_event.is_set():
                    self._mark_remaining_stopped(idx)
                    break

                item.status = "running"
                item.started_at_ms = int(time.time() * 1000)
                item.note = "Đang xác thực phiên (RAM -> Lớp 1 API + Captcha cục bộ)..."
                self._emit_progress(idx, item)

                company = companies_by_mst.get(item.mst)
                if not company:
                    item.status = "attention"
                    item.code = "company_not_found"
                    item.note = f"Không tìm thấy hồ sơ MST {item.mst} trong kho công ty."
                    item.finished_at_ms = int(time.time() * 1000)
                    self._emit_progress(idx, item)
                    continue

                # Bước 1: Xác thực 3 lớp (cô lập lỗi từng MST)
                try:
                    auth_res = self.auth.ensure_authenticated(
                        item.mst,
                        portal=item.portal,
                        force_relogin=bool(options.get("forceRelogin", False)),
                        stop_event=self._stop_event,
                    )
                except Exception as err:
                    auth_res = {
                        "ok": False,
                        "code": "auth_exception",
                        "requiresWebview": True,
                        "message": f"Lỗi xác thực ngoài dự kiến: {err}",
                    }

                if self._stop_event.is_set() or auth_res.get("code") == "stopped":
                    item.status = "stopped"
                    item.code = "stopped"
                    item.note = "Đã dừng theo yêu cầu người dùng."
                    item.finished_at_ms = int(time.time() * 1000)
                    self._mark_remaining_stopped(idx + 1)
                    self._emit_progress(idx, item)
                    break

                if not auth_res.get("ok"):
                    item.status = "attention"
                    item.code = str(auth_res.get("code") or "auth_failed")
                    item.requires_webview = bool(auth_res.get("requiresWebview", False))
                    item.note = str(auth_res.get("message") or "Cần kiểm tra lại đăng nhập cho công ty này.")
                    item.finished_at_ms = int(time.time() * 1000)
                    self._emit_progress(idx, item)
                    continue

                item.layer = int(auth_res.get("layer") or 0)
                item.note = f"Đã xác thực Lớp {item.layer} — đang thực hiện đồng bộ..."
                self._emit_progress(idx, item)

                # Bước 2: Gọi handler nghiệp vụ cho công ty hiện tại (cô lập ngoại lệ)
                try:
                    task_res = self._task_handler(
                        company,
                        dict(auth_res.get("session") or {}),
                        options,
                        self._stop_event,
                    )
                except Exception as err:
                    task_res = {
                        "ok": False,
                        "code": "task_exception",
                        "message": f"Lỗi xử lý nghiệp vụ: {err}",
                    }

                if task_res.get("ok"):
                    item.status = "done"
                    item.code = "ok"
                    item.processed_count = int(task_res.get("processedCount") or 0)
                    item.note = str(task_res.get("message") or "Hoàn tất xử lý công ty.")
                    item.extra = dict(task_res.get("extra") or {})
                    self.db.mark_company_synced(item.mst)
                    item.finished_at_ms = int(time.time() * 1000)
                    self._emit_progress(idx, item)
                    if self._stop_event.is_set():
                        self._mark_remaining_stopped(idx + 1)
                        break
                    continue

                if self._stop_event.is_set() or task_res.get("code") == "stopped":
                    item.status = "stopped"
                    item.code = "stopped"
                    item.note = str(task_res.get("message") or "Đã dừng an toàn, dữ liệu trước đó đã được lưu.")
                    item.finished_at_ms = int(time.time() * 1000)
                    self._mark_remaining_stopped(idx + 1)
                    self._emit_progress(idx, item)
                    break

                item.status = "attention"
                item.code = str(task_res.get("code") or "task_failed")
                item.requires_webview = bool(task_res.get("requiresWebview", False))
                item.note = str(task_res.get("message") or "Công ty gặp lỗi, đã bỏ qua để chạy tiếp.")
                item.finished_at_ms = int(time.time() * 1000)
                self._emit_progress(idx, item)
        finally:
            with self._lock:
                self._running = False
                self._finished_at_ms = int(time.time() * 1000)
            self._emit("batch_completed", self.get_snapshot())

    def _mark_remaining_stopped(self, start_idx: int) -> None:
        now = int(time.time() * 1000)
        for rest in self._items[start_idx:]:
            if rest.status == "queued":
                rest.status = "stopped"
                rest.code = "stopped"
                rest.note = "Đã hủy do người dùng bấm Dừng ngay."
                rest.finished_at_ms = now

    def _emit_progress(self, idx: int, item: BatchItemState) -> None:
        snap = self.get_snapshot()
        snap["currentIndex"] = idx
        snap["item"] = item.to_dict()
        self._emit("batch_progress", snap)

    def _default_stage3_handler(
        self,
        company: dict[str, Any],
        session: dict[str, Any],
        options: dict[str, Any],
        stop_event: threading.Event,
    ) -> dict[str, Any]:
        """Handler chuẩn Chặng 3: xác nhận phiên 3 lớp & kiểm kê dữ liệu đệm SQLite (Chặng 4/5 cắm bộ tải thật)."""
        if stop_event.is_set():
            return {"ok": False, "code": "stopped", "message": "Đã dừng theo yêu cầu."}

        cached = self.db.list_invoices(mst_cty=company["mst"])
        layer = int(session.get("layer") or 1)
        portal = str(session.get("portal") or "hddt").upper()
        date_from = str(options.get("fromDate") or "")
        date_to = str(options.get("toDate") or "")
        date_note = f" ({date_from} -> {date_to})" if date_from and date_to else ""
        return {
            "ok": True,
            "processedCount": len(cached),
            "message": (
                f"Xác thực {portal} Lớp {layer} thành công{date_note} · "
                f"SQLite hiện lưu {len(cached)} hóa đơn sẵn sàng đồng bộ 2 bước."
            ),
            "extra": {"cachedInvoices": len(cached), "layer": layer},
        }
