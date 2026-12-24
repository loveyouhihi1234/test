import React from "react";
import { Building2 } from "lucide-react";
import type { CompanyRecord, NavSection } from "../types";

interface TopBarProps {
  activeSection: NavSection;
  companies: CompanyRecord[];
  activeMst: string;
  onSelectMst: (mst: string) => void;
  primaryActionLabel: string;
  primaryActionDisabled?: boolean;
  onPrimaryAction: () => void;
}

const SECTION_LABELS: Record<NavSection, string> = {
  hddt: "Hóa đơn điện tử",
  hoso: "Hồ sơ thuế DVC",
  companies: "Kho công ty & Multi-MST",
  settings: "Cài đặt & Bản quyền",
};

export const TopBar: React.FC<TopBarProps> = ({
  activeSection,
  companies,
  activeMst,
  onSelectMst,
  primaryActionLabel,
  primaryActionDisabled = false,
  onPrimaryAction,
}) => {
  return (
    <header className="flex h-16 shrink-0 items-center justify-between gap-8 border-b border-[#E2E8F0] bg-white px-6 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
      {/* Vùng 1: Breadcrumb ngữ cảnh 1 dòng */}
      <div className="flex min-w-0 items-center gap-2 text-sm whitespace-nowrap">
        <span className="font-medium text-[#64748B]">TaxCap Desktop</span>
        <span className="text-[#CBD5E1]" aria-hidden="true">
          /
        </span>
        <h1 className="truncate text-[15px] font-bold tracking-tight text-[#0F172A]">
          {SECTION_LABELS[activeSection]}
        </h1>
      </div>

      {/* Vùng 2: Bộ chọn công ty làm việc hiện hành */}
      <div className="flex min-w-0 max-w-lg flex-1 items-center justify-center">
        <label htmlFor="active-company-select" className="sr-only">
          Chọn công ty đang làm việc
        </label>
        <div className="relative w-full max-w-md">
          <Building2
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-[#64748B]"
          />
          <select
            id="active-company-select"
            value={activeMst}
            onChange={(e) => onSelectMst(e.target.value)}
            className="h-9 w-full rounded-lg border border-[#CBD5E1] bg-[#F8FAFC] pr-8 pl-9 text-[13px] font-medium text-[#0F172A] transition-colors hover:border-[#94A3B8] focus:border-[#0B6BCB] focus:bg-white focus:outline-none focus:ring-2 focus:ring-[#0B6BCB]/15"
          >
            {companies.length === 0 ? (
              <option value="">Chưa có công ty nào trong kho</option>
            ) : (
              companies.map((c) => (
                <option key={c.mst} value={c.mst}>
                  {c.mst} — {c.name}
                </option>
              ))
            )}
          </select>
        </div>
      </div>

      {/* Vùng 3: Duy nhất 1 nút hành động chính */}
      <div className="shrink-0">
        <button
          type="button"
          onClick={onPrimaryAction}
          disabled={primaryActionDisabled}
          className="inline-flex h-10 items-center justify-center rounded-lg bg-[#0B6BCB] px-5 text-[13px] font-semibold text-white shadow-[0_1px_2px_rgba(11,107,203,0.25)] transition-colors duration-150 hover:bg-[#0958A8] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#0B6BCB] disabled:opacity-50 whitespace-nowrap shrink-0"
        >
          {primaryActionLabel}
        </button>
      </div>
    </header>
  );
};
