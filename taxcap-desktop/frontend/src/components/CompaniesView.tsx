import React, { useEffect, useMemo, useRef, useState } from "react";
import { Building2, Globe, KeyRound, Plus, Search, ShieldCheck, Store, Trash2, X, Zap } from "lucide-react";
import type {
  AuthActionResult,
  AuthPortal,
  CompanyRecord,
  CompanySaveInput,
  SessionStatusMap,
} from "../types";
import { normalizeMst } from "../utils/accounting";

interface CompaniesViewProps {
  companies: CompanyRecord[];
  selectedMsts: string[];
  sessionStatuses: SessionStatusMap;
  dpapiBackend: string;
  addTriggerSignal: number;
  onToggleSelectMst: (mst: string) => void;
  onToggleSelectAll: () => void;
  onSaveCompany: (input: CompanySaveInput) => Promise<{ ok: boolean; message?: string }>;
  onDeleteCompany: (mst: string) => Promise<void>;
  onTestCompanyLogin: (mst: string, portal: AuthPortal) => Promise<AuthActionResult>;
  onOpenWebviewLogin: (mst: string, portal: AuthPortal) => Promise<AuthActionResult>;
  onSetManualSession: (mst: string, hddtJwt: string, dvcCookie: string) => Promise<AuthActionResult>;
  onClearManualSession: (mst: string, portal?: AuthPortal | "") => Promise<AuthActionResult>;
  onRunBatchForSelected: () => void;
}

export const CompaniesView: React.FC<CompaniesViewProps> = ({
  companies,
  selectedMsts,
  sessionStatuses,
  dpapiBackend,
  addTriggerSignal,
  onToggleSelectMst,
  onToggleSelectAll,
  onSaveCompany,
  onDeleteCompany,
  onTestCompanyLogin,
  onOpenWebviewLogin,
  onSetManualSession,
  onClearManualSession,
  onRunBatchForSelected,
}) => {
  const [searchQuery, setSearchQuery] = useState("");
  const [modalOpen, setModalOpen] = useState(false);
  const [editingMst, setEditingMst] = useState<string | null>(null);
  const [mstInput, setMstInput] = useState("");
  const [nameInput, setNameInput] = useState("");
  const [entityType, setEntityType] = useState<"DN" | "HKD">("DN");
  const [hddtUser, setHddtUser] = useState("");
  const [hddtPwd, setHddtPwd] = useState("");
  const [dvcUser, setDvcUser] = useState("");
  const [dvcPwd, setDvcPwd] = useState("");
  const [notes, setNotes] = useState("");
  const [formError, setFormError] = useState("");
  const [saving, setSaving] = useState(false);

  // Hộp thoại Xác thực 3 lớp (Lớp 1 API+Captcha, Lớp 2 WebView2, Lớp 3 RAM-only JWT/Cookie)
  const [manualAuthMst, setManualAuthMst] = useState<string | null>(null);
  const [manualToken, setManualToken] = useState("");
  const [manualCookie, setManualCookie] = useState("");
  const [manualStatus, setManualStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [authBusy, setAuthBusy] = useState(false);

  const lastAddSignalRef = useRef<number>(addTriggerSignal);

  const openAddModal = () => {
    setEditingMst(null);
    setMstInput("");
    setNameInput("");
    setEntityType("DN");
    setHddtUser("");
    setHddtPwd("");
    setDvcUser("");
    setDvcPwd("");
    setNotes("");
    setFormError("");
    setModalOpen(true);
  };

  useEffect(() => {
    if (addTriggerSignal !== lastAddSignalRef.current) {
      lastAddSignalRef.current = addTriggerSignal;
      openAddModal();
    }
  });

  const openEditModal = (company: CompanyRecord) => {
    setEditingMst(company.mst);
    setMstInput(company.mst);
    setNameInput(company.name);
    setEntityType(company.entityType);
    setHddtUser(company.hddtUsername);
    setHddtPwd("");
    setDvcUser(company.dvcUsername);
    setDvcPwd("");
    setNotes(company.notes);
    setFormError("");
    setModalOpen(true);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const norm = normalizeMst(mstInput);
    if (!norm) {
      setFormError("Mã số thuế phải gồm 10 số hoặc 13 số (ví dụ: 0101234567 hoặc 0101234567-001).");
      return;
    }
    if (!nameInput.trim()) {
      setFormError("Vui lòng nhập tên doanh nghiệp hoặc hộ kinh doanh.");
      return;
    }
    setSaving(true);
    setFormError("");
    try {
      const res = await onSaveCompany({
        mst: norm,
        name: nameInput.trim(),
        entityType,
        hddtUsername: hddtUser.trim() || norm,
        hddtPassword: hddtPwd || undefined,
        dvcUsername: dvcUser.trim() || `${norm}-ql`,
        dvcPassword: dvcPwd || undefined,
        notes: notes.trim(),
      });
      if (!res.ok) {
        setFormError(res.message || "Không lưu được công ty.");
      } else {
        setModalOpen(false);
      }
    } finally {
      setSaving(false);
    }
  };

  const filteredCompanies = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return companies;
    return companies.filter(
      (c) =>
        c.mst.toLowerCase().includes(q) ||
        c.name.toLowerCase().includes(q) ||
        c.notes.toLowerCase().includes(q),
    );
  }, [companies, searchQuery]);

  const dnCount = useMemo(() => companies.filter((c) => c.entityType === "DN").length, [companies]);
  const hkdCount = companies.length - dnCount;
  const allSelected = companies.length > 0 && selectedMsts.length === companies.length;
  const previewNormMst = normalizeMst(mstInput);

  return (
    <div className="mx-auto flex h-full w-full max-w-[1440px] flex-col gap-5 p-6">
      {/* 1. Dải 3 chỉ số kho công ty Multi-MST */}
      <section aria-label="Tổng quan kho công ty" className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Tổng số đơn vị trong kho</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
              <ShieldCheck className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#0F172A] tabular-nums">
            {companies.length}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">
            Bảo mật cục bộ bằng {dpapiBackend === "windows-dpapi" ? "Windows DPAPI (Crypt32)" : "Khóa cục bộ"}
          </div>
        </div>

        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Doanh nghiệp (Tờ khai 01/GTGT)</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#F0FDF4] text-[#16A34A]">
              <Building2 className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#0F172A] tabular-nums">
            {dnCount}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">Tách riêng thư mục WebView2 cho từng MST</div>
        </div>

        <div className="rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-[#475569]">Hộ kinh doanh (Bảng kê 01-2)</span>
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#FFFBEB] text-[#D97706]">
              <Store className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-2 font-mono text-[24px] leading-none font-bold text-[#0F172A] tabular-nums">
            {hkdCount}
          </div>
          <div className="mt-1.5 text-xs text-[#64748B]">
            {selectedMsts.length > 0
              ? `Đang chọn ${selectedMsts.length} đơn vị cho lô Multi-MST`
              : "Tích chọn nhiều dòng để chạy lô tự động"}
          </div>
        </div>
      </section>

      {/* 2. Thanh tìm kiếm và hành động Kho công ty */}
      <section className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[#E2E8F0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
        <div className="relative w-full max-w-md">
          <Search className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-[#94A3B8]" />
          <label htmlFor="company-search" className="sr-only">
            Tìm công ty theo MST hoặc tên
          </label>
          <input
            id="company-search"
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Tìm theo mã số thuế, tên doanh nghiệp hoặc ghi chú..."
            className="h-9 w-full rounded-lg border border-[#CBD5E1] bg-white pr-3 pl-9 text-xs text-[#0F172A] focus:border-[#0B6BCB] focus:outline-none focus:ring-2 focus:ring-[#0B6BCB]/15"
          />
        </div>

        <div className="flex items-center gap-2.5">
          {selectedMsts.length > 0 && (
            <button
              type="button"
              onClick={onRunBatchForSelected}
              className="inline-flex h-9 items-center rounded-lg border border-[#0B6BCB] bg-[#EFF6FF] px-4 text-xs font-semibold text-[#0B6BCB] hover:bg-[#DBEAFE] whitespace-nowrap"
            >
              Chuyển sang tải {selectedMsts.length} công ty đã chọn
            </button>
          )}
          <button
            type="button"
            onClick={openAddModal}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-[#CBD5E1] bg-white px-4 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
          >
            <Plus className="h-4 w-4 text-[#0B6BCB]" />
            Thêm công ty
          </button>
        </div>
      </section>

      {/* 3. Bảng danh sách công ty */}
      <section className="flex-1 overflow-hidden rounded-xl border border-[#E2E8F0] bg-white shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-[#E2E8F0] bg-[#F8FAFC] text-[#475569]">
              <tr>
                <th className="w-10 px-4 py-3">
                  <input
                    type="checkbox"
                    aria-label="Chọn tất cả công ty cho lô Multi-MST"
                    checked={allSelected}
                    onChange={onToggleSelectAll}
                    className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                  />
                </th>
                <th className="px-4 py-3 font-semibold">Mã số thuế</th>
                <th className="px-4 py-3 font-semibold">Tên doanh nghiệp / Hộ KD</th>
                <th className="px-4 py-3 font-semibold">Phân loại</th>
                <th className="px-4 py-3 font-semibold">Tài khoản HĐĐT</th>
                <th className="px-4 py-3 font-semibold">Tài khoản DVC</th>
                <th className="px-4 py-3 text-right font-semibold">Thao tác</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F5F9]">
              {filteredCompanies.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-12 text-center text-[#64748B]">
                    {companies.length === 0 ? (
                      <>
                        Chưa có công ty nào trong kho. Hãy bấm <strong>Thêm công ty</strong> để bắt đầu.
                      </>
                    ) : (
                      "Không tìm thấy công ty nào khớp từ khóa."
                    )}
                  </td>
                </tr>
              ) : (
                filteredCompanies.map((c) => {
                  const checked = selectedMsts.includes(c.mst);
                  return (
                    <tr key={c.mst} className={checked ? "bg-[#EFF6FF]/45 hover:bg-[#EFF6FF]/70" : "hover:bg-[#F8FAFC]"}>
                      <td className="px-4 py-3">
                        <input
                          type="checkbox"
                          aria-label={`Chọn công ty ${c.mst}`}
                          checked={checked}
                          onChange={() => onToggleSelectMst(c.mst)}
                          className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                        />
                      </td>
                      <td className="px-4 py-3 font-mono font-semibold text-[#0F172A] tabular-nums whitespace-nowrap">
                        {c.mst}
                      </td>
                      <td className="px-4 py-3">
                        <div className="font-semibold text-[#0F172A]">{c.name}</div>
                        {c.notes && <div className="mt-0.5 text-[11px] text-[#64748B]">{c.notes}</div>}
                      </td>
                      <td className="px-4 py-3 text-[#334155] whitespace-nowrap">
                        {c.entityType === "HKD" ? "Hộ kinh doanh (01-2)" : "Doanh nghiệp (01/GTGT)"}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-mono text-[#0F172A]">{c.hddtUsername || "—"}</div>
                        {sessionStatuses[c.mst]?.hddt?.authenticated ? (
                          <div className="text-[11px] font-semibold text-[#0B6BCB]">
                            Phiên RAM · Lớp {sessionStatuses[c.mst]?.hddt?.layer}
                          </div>
                        ) : (
                          <div className={c.hasHddtPassword ? "text-[11px] font-medium text-[#16A34A]" : "text-[11px] font-medium text-[#D97706]"}>
                            {c.hasHddtPassword ? "DPAPI đã mã hóa" : "Chưa lưu mật khẩu"}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap">
                        <div className="font-mono text-[#0F172A]">{c.dvcUsername || "—"}</div>
                        {sessionStatuses[c.mst]?.dvc?.authenticated ? (
                          <div className="text-[11px] font-semibold text-[#0B6BCB]">
                            Phiên RAM · Lớp {sessionStatuses[c.mst]?.dvc?.layer}
                          </div>
                        ) : (
                          <div className={c.hasDvcPassword ? "text-[11px] font-medium text-[#16A34A]" : "text-[11px] text-[#64748B]"}>
                            {c.hasDvcPassword ? "DPAPI đã mã hóa" : "Dùng WebView2 / VNeID"}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-3 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => openEditModal(c)}
                            className="h-8 rounded-md border border-[#CBD5E1] bg-white px-2.5 text-xs font-medium text-[#0F172A] hover:bg-[#F1F5F9] whitespace-nowrap shrink-0"
                          >
                            Sửa
                          </button>
                          <button
                            type="button"
                            title="Quản lý xác thực 3 lớp (Lớp 1 API+Captcha · Lớp 2 WebView2 · Lớp 3 JWT/Cookie)"
                            onClick={() => {
                              setManualAuthMst(c.mst);
                              setManualToken("");
                              setManualCookie("");
                              setManualStatus(null);
                            }}
                            className="inline-flex h-8 items-center gap-1 rounded-md border border-[#E2E8F0] bg-[#F8FAFC] px-2.5 text-xs font-medium text-[#475569] hover:text-[#0F172A] whitespace-nowrap shrink-0"
                          >
                            <KeyRound className="h-3.5 w-3.5 shrink-0" />
                            Phiên 3 lớp
                          </button>
                          <button
                            type="button"
                            aria-label={`Xóa công ty ${c.mst}`}
                            onClick={() => onDeleteCompany(c.mst)}
                            className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md border border-[#FECACA] bg-white text-[#DC2626] hover:bg-[#FEF2F2]"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Modal Thêm / Sửa Công ty */}
      {modalOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={editingMst ? "Cập nhật công ty" : "Thêm công ty mới"}
          className="fixed inset-0 z-40 flex items-center justify-center bg-[#0F172A]/45 p-4"
        >
          <div className="w-full max-w-lg rounded-xl border border-[#E2E8F0] bg-white p-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-[#E2E8F0] pb-3">
              <h3 className="text-base font-bold text-[#0F172A]">
                {editingMst ? `Cập nhật công ty ${editingMst}` : "Thêm công ty vào Kho Multi-MST"}
              </h3>
              <button
                type="button"
                aria-label="Đóng hộp thoại"
                onClick={() => setModalOpen(false)}
                className="rounded-md p-1 text-[#64748B] hover:bg-[#F1F5F9]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <form onSubmit={handleSubmit} className="mt-4 space-y-3.5 text-xs">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="company-mst" className="block font-semibold text-[#334155]">
                    Mã số thuế
                  </label>
                  <input
                    id="company-mst"
                    type="text"
                    disabled={Boolean(editingMst)}
                    value={mstInput}
                    onChange={(e) => setMstInput(e.target.value)}
                    placeholder="0101234567 hoặc 0101234567-001"
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 font-mono text-xs disabled:bg-[#F8FAFC]"
                  />
                  {mstInput && previewNormMst && previewNormMst !== mstInput.trim() && (
                    <div className="mt-1 text-[11px] text-[#0B6BCB]">
                      Chuẩn hóa thành: <span className="font-mono font-semibold">{previewNormMst}</span>
                    </div>
                  )}
                </div>

                <div>
                  <label htmlFor="company-type" className="block font-semibold text-[#334155]">
                    Loại hình kế toán
                  </label>
                  <select
                    id="company-type"
                    value={entityType}
                    onChange={(e) => setEntityType(e.target.value as "DN" | "HKD")}
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] bg-white px-3 text-xs"
                  >
                    <option value="DN">Doanh nghiệp (Xuất Tờ khai 01/GTGT)</option>
                    <option value="HKD">Hộ kinh doanh (Xuất Bảng kê 01-2)</option>
                  </select>
                </div>
              </div>

              <div>
                <label htmlFor="company-name" className="block font-semibold text-[#334155]">
                  Tên doanh nghiệp / Hộ kinh doanh
                </label>
                <input
                  id="company-name"
                  type="text"
                  value={nameInput}
                  onChange={(e) => setNameInput(e.target.value)}
                  placeholder="Công ty TNHH..."
                  className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 text-xs"
                />
              </div>

              <div className="grid grid-cols-1 gap-3 border-t border-[#F1F5F9] pt-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="company-hddt-user" className="block font-semibold text-[#334155]">
                    Tài khoản HĐĐT
                  </label>
                  <input
                    id="company-hddt-user"
                    type="text"
                    value={hddtUser}
                    onChange={(e) => setHddtUser(e.target.value)}
                    placeholder="Mặc định theo MST"
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 font-mono text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="company-hddt-pwd" className="block font-semibold text-[#334155]">
                    Mật khẩu HĐĐT (mã hóa DPAPI)
                  </label>
                  <input
                    id="company-hddt-pwd"
                    type="password"
                    value={hddtPwd}
                    onChange={(e) => setHddtPwd(e.target.value)}
                    placeholder={editingMst ? "Để trống nếu giữ nguyên mật khẩu cũ" : "Nhập mật khẩu cổng HĐĐT"}
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 text-xs"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="company-dvc-user" className="block font-semibold text-[#334155]">
                    Tài khoản DVC / Thuế ĐT
                  </label>
                  <input
                    id="company-dvc-user"
                    type="text"
                    value={dvcUser}
                    onChange={(e) => setDvcUser(e.target.value)}
                    placeholder="Ví dụ: 0101234567-ql"
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 font-mono text-xs"
                  />
                </div>
                <div>
                  <label htmlFor="company-dvc-pwd" className="block font-semibold text-[#334155]">
                    Mật khẩu DVC (tùy chọn nếu quét VNeID)
                  </label>
                  <input
                    id="company-dvc-pwd"
                    type="password"
                    value={dvcPwd}
                    onChange={(e) => setDvcPwd(e.target.value)}
                    placeholder={editingMst ? "Để trống nếu giữ nguyên" : "Nhập mật khẩu DVC"}
                    className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 text-xs"
                  />
                </div>
              </div>

              <div>
                <label htmlFor="company-notes" className="block font-semibold text-[#334155]">
                  Ghi chú nội bộ
                </label>
                <input
                  id="company-notes"
                  type="text"
                  value={notes}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder="Ví dụ: Kê khai theo quý, ưu tiên PDF 53%"
                  className="mt-1 h-9 w-full rounded-lg border border-[#CBD5E1] px-3 text-xs"
                />
              </div>

              {formError && (
                <div role="alert" className="font-semibold text-[#DC2626]">
                  {formError}
                </div>
              )}

              <div className="flex justify-end gap-2.5 pt-2">
                <button
                  type="button"
                  onClick={() => setModalOpen(false)}
                  className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-4 font-semibold text-[#334155] hover:bg-[#F8FAFC]"
                >
                  Hủy
                </button>
                <button
                  type="submit"
                  disabled={saving}
                  className="h-9 rounded-lg bg-[#0B6BCB] px-5 font-semibold text-white hover:bg-[#0958A8] disabled:opacity-55"
                >
                  {saving ? "Đang lưu..." : "Lưu vào Kho DPAPI"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Modal Xác thực 3 lớp (Lớp 1 API+Captcha · Lớp 2 WebView2 · Lớp 3 RAM-only) */}
      {manualAuthMst && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Quản lý xác thực 3 lớp"
          className="fixed inset-0 z-40 flex items-center justify-center bg-[#0F172A]/45 p-4"
        >
          <div className="w-full max-w-xl rounded-xl border border-[#E2E8F0] bg-white p-6 shadow-2xl">
            <div className="flex items-center justify-between border-b border-[#E2E8F0] pb-3">
              <div>
                <h3 className="text-sm font-bold text-[#0F172A]">
                  Xác thực 3 lớp · MST <span className="font-mono">{manualAuthMst}</span>
                </h3>
                <p className="mt-0.5 text-[11px] text-[#64748B]">
                  Mọi phiên JWT &amp; Cookie chỉ lưu trên RAM trong suốt phiên chạy, không ghi log hay lưu đĩa.
                </p>
              </div>
              <button
                type="button"
                aria-label="Đóng hộp thoại xác thực 3 lớp"
                onClick={() => setManualAuthMst(null)}
                className="rounded-md p-1 text-[#64748B] hover:bg-[#F1F5F9]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* Trạng thái phiên RAM hiện tại */}
            <div className="mt-3.5 grid grid-cols-2 gap-3 rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-3 text-xs">
              <div>
                <div className="text-[11px] font-medium text-[#64748B]">Cổng Hóa đơn điện tử</div>
                <div className="mt-0.5 font-semibold text-[#0F172A]">
                  {sessionStatuses[manualAuthMst]?.hddt?.authenticated
                    ? `Đang có phiên (Lớp ${sessionStatuses[manualAuthMst]?.hddt?.layer})`
                    : "Chưa có phiên trên RAM"}
                </div>
              </div>
              <div>
                <div className="text-[11px] font-medium text-[#64748B]">Cổng Dịch vụ công Thuế</div>
                <div className="mt-0.5 font-semibold text-[#0F172A]">
                  {sessionStatuses[manualAuthMst]?.dvc?.authenticated
                    ? `Đang có phiên (Lớp ${sessionStatuses[manualAuthMst]?.dvc?.layer})`
                    : "Chưa có phiên trên RAM"}
                </div>
              </div>
            </div>

            {/* Lớp 1 + Lớp 2 */}
            <div className="mt-4 grid grid-cols-1 gap-3 border-b border-[#F1F5F9] pb-4 text-xs sm:grid-cols-2">
              <div className="rounded-lg border border-[#E2E8F0] p-3">
                <div className="flex items-center gap-1.5 font-semibold text-[#0F172A]">
                  <Zap className="h-3.5 w-3.5 text-[#0B6BCB]" />
                  <span>Lớp 1 · API + Captcha cục bộ</span>
                </div>
                <p className="mt-1 text-[11px] text-[#64748B]">
                  Giải Captcha SVG (&lt;5ms) hoặc ONNX tại máy từ mật khẩu DPAPI.
                </p>
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={authBusy}
                    onClick={async () => {
                      setAuthBusy(true);
                      try {
                        const res = await onTestCompanyLogin(manualAuthMst, "hddt");
                        setManualStatus({ ok: res.ok, text: res.message });
                      } finally {
                        setAuthBusy(false);
                      }
                    }}
                    className="h-8 rounded-md border border-[#0B6BCB] bg-[#EFF6FF] px-3 text-xs font-semibold text-[#0B6BCB] hover:bg-[#DBEAFE] disabled:opacity-50 whitespace-nowrap"
                  >
                    Đăng nhập HĐĐT
                  </button>
                  <button
                    type="button"
                    disabled={authBusy}
                    onClick={async () => {
                      setAuthBusy(true);
                      try {
                        const res = await onTestCompanyLogin(manualAuthMst, "dvc");
                        setManualStatus({ ok: res.ok, text: res.message });
                      } finally {
                        setAuthBusy(false);
                      }
                    }}
                    className="h-8 rounded-md border border-[#CBD5E1] bg-white px-3 text-xs font-semibold text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-50 whitespace-nowrap"
                  >
                    Đăng nhập DVC
                  </button>
                </div>
              </div>

              <div className="rounded-lg border border-[#E2E8F0] p-3">
                <div className="flex items-center gap-1.5 font-semibold text-[#0F172A]">
                  <Globe className="h-3.5 w-3.5 text-[#0B6BCB]" />
                  <span>Lớp 2 · WebView2 / VNeID</span>
                </div>
                <p className="mt-1 text-[11px] text-[#64748B]">
                  Mở cửa sổ trình duyệt cô lập từng MST và tự thu cả HttpOnly Cookie.
                </p>
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={authBusy}
                    onClick={async () => {
                      setAuthBusy(true);
                      try {
                        const res = await onOpenWebviewLogin(manualAuthMst, "hddt");
                        setManualStatus({ ok: res.ok, text: res.message });
                      } finally {
                        setAuthBusy(false);
                      }
                    }}
                    className="h-8 rounded-md border border-[#CBD5E1] bg-white px-3 text-xs font-semibold text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-50 whitespace-nowrap"
                  >
                    WebView2 HĐĐT
                  </button>
                  <button
                    type="button"
                    disabled={authBusy}
                    onClick={async () => {
                      setAuthBusy(true);
                      try {
                        const res = await onOpenWebviewLogin(manualAuthMst, "dvc");
                        setManualStatus({ ok: res.ok, text: res.message });
                      } finally {
                        setAuthBusy(false);
                      }
                    }}
                    className="h-8 rounded-md border border-[#CBD5E1] bg-white px-3 text-xs font-semibold text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-50 whitespace-nowrap"
                  >
                    WebView2 DVC / VNeID
                  </button>
                </div>
              </div>
            </div>

            {/* Lớp 3: Nhập tay JWT / Cookie thuần RAM */}
            <div className="mt-4 space-y-3 text-xs">
              <div className="font-semibold text-[#0F172A]">
                Lớp 3 · Dự phòng thủ công (Dán JWT Bearer / Cookie header)
              </div>
              <div>
                <label htmlFor="manual-jwt" className="block font-semibold text-[#334155]">
                  JWT Token cổng HĐĐT (Bearer)
                </label>
                <textarea
                  id="manual-jwt"
                  rows={2}
                  value={manualToken}
                  onChange={(e) => setManualToken(e.target.value)}
                  placeholder="eyJhbGciOi..."
                  className="mt-1 w-full rounded-lg border border-[#CBD5E1] p-2.5 font-mono text-[11px]"
                />
              </div>
              <div>
                <label htmlFor="manual-cookie" className="block font-semibold text-[#334155]">
                  Chuỗi Cookie cổng DVC / Thuế điện tử
                </label>
                <textarea
                  id="manual-cookie"
                  rows={2}
                  value={manualCookie}
                  onChange={(e) => setManualCookie(e.target.value)}
                  placeholder="JSESSIONID=...; XSRF-TOKEN=..."
                  className="mt-1 w-full rounded-lg border border-[#CBD5E1] p-2.5 font-mono text-[11px]"
                />
              </div>

              {manualStatus && (
                <div
                  role="status"
                  className={`rounded-lg border px-3 py-2 text-xs font-medium ${
                    manualStatus.ok
                      ? "border-[#BBF7D0] bg-[#F0FDF4] text-[#15803D]"
                      : "border-[#FECACA] bg-[#FEF2F2] text-[#B91C1C]"
                  }`}
                >
                  {manualStatus.text}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
                <button
                  type="button"
                  disabled={authBusy}
                  onClick={async () => {
                    setAuthBusy(true);
                    try {
                      const res = await onClearManualSession(manualAuthMst, "");
                      setManualStatus({ ok: res.ok, text: res.message });
                    } finally {
                      setAuthBusy(false);
                    }
                  }}
                  className="h-9 rounded-lg border border-[#FECACA] bg-white px-3.5 text-xs font-semibold text-[#DC2626] hover:bg-[#FEF2F2] disabled:opacity-50"
                >
                  Xóa phiên RAM
                </button>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setManualAuthMst(null)}
                    className="h-9 rounded-lg border border-[#CBD5E1] px-4 font-semibold text-[#334155]"
                  >
                    Đóng
                  </button>
                  <button
                    type="button"
                    disabled={authBusy}
                    onClick={async () => {
                      setAuthBusy(true);
                      try {
                        const res = await onSetManualSession(manualAuthMst, manualToken, manualCookie);
                        setManualStatus({ ok: res.ok, text: res.message });
                        if (res.ok) {
                          setManualToken("");
                          setManualCookie("");
                        }
                      } finally {
                        setAuthBusy(false);
                      }
                    }}
                    className="h-9 rounded-lg bg-[#0B6BCB] px-4 font-semibold text-white hover:bg-[#0958A8] disabled:opacity-50"
                  >
                    Áp dụng phiên tạm
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
