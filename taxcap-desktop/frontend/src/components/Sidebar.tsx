import React from "react";
import { Building2, Download, FileSpreadsheet, FolderArchive, Settings } from "lucide-react";
import type { LicenseStatusPayload, NavSection } from "../types";

interface SidebarProps {
  activeSection: NavSection;
  onSelectSection: (section: NavSection) => void;
  licenseStatus: LicenseStatusPayload;
  companyCount: number;
  runtimeMode?: "pywebview" | "browser-preview";
}

const NAV_ITEMS: Array<{
  id: NavSection;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}> = [
  { id: "hddt", label: "Hóa đơn điện tử", icon: FileSpreadsheet },
  { id: "hoso", label: "Hồ sơ thuế DVC", icon: FolderArchive },
  { id: "companies", label: "Kho công ty & Multi-MST", icon: Building2 },
  { id: "settings", label: "Cài đặt & Bản quyền", icon: Settings },
];

export const BrandEmblem: React.FC<{ className?: string }> = ({ className = "h-8 w-8" }) => (
  <svg
    viewBox="0 0 36 36"
    fill="none"
    aria-hidden="true"
    className={className}
  >
    <rect width="36" height="36" rx="9" fill="#0B6BCB" />
    <path
      d="M10 11.5H26M18 11.5V25.5"
      stroke="#FFFFFF"
      strokeWidth="2.6"
      strokeLinecap="round"
    />
    <path
      d="M12.5 19.5H15.5M20.5 19.5H24.5M20.5 24H25"
      stroke="#93C5FD"
      strokeWidth="2.2"
      strokeLinecap="round"
    />
  </svg>
);

export const Sidebar: React.FC<SidebarProps> = ({
  activeSection,
  onSelectSection,
  licenseStatus,
  companyCount,
  runtimeMode = "pywebview",
}) => {
  const userName = licenseStatus.license.userName || "Chưa kích hoạt";
  const expiresLabel =
    !licenseStatus.license.expiresAt || licenseStatus.license.expiresAt === "FOREVER"
      ? "Vĩnh viễn"
      : `Hạn ${licenseStatus.license.expiresAt}`;

  return (
    <aside
      aria-label="Điều hướng chính TaxCap Desktop"
      className="flex h-full w-64 shrink-0 flex-col border-r border-[#1E293B] bg-[#0B1220] text-[#E2E8F0]"
    >
      {/* Nhận diện thương hiệu desktop tinh gọn 1 dòng */}
      <div className="flex h-16 items-center gap-3 border-b border-white/10 px-5">
        <BrandEmblem className="h-8 w-8 shrink-0" />
        <span className="text-[16px] font-bold tracking-tight text-white whitespace-nowrap">
          TaxCap Desktop
        </span>
      </div>

      {/* Danh sách 4 phân hệ nghiệp vụ chính */}
      <nav className="flex-1 space-y-1.5 px-3 py-5">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = activeSection === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectSection(item.id)}
              aria-current={active ? "page" : undefined}
              className={`group flex w-full items-center justify-between rounded-lg px-3.5 py-2.5 text-left text-[13.5px] transition-colors duration-150 whitespace-nowrap ${
                active
                  ? "bg-[#0B6BCB] font-semibold text-white shadow-[0_1px_2px_rgba(0,0,0,0.25)]"
                  : "font-medium text-[#CBD5E1] hover:bg-white/6 hover:text-white"
              }`}
            >
              <span className="flex items-center gap-3 truncate">
                <Icon
                  className={`h-4 w-4 shrink-0 transition-colors ${
                    active ? "text-white" : "text-[#94A3B8] group-hover:text-[#E2E8F0]"
                  }`}
                />
                <span className="truncate">{item.label}</span>
              </span>
              {item.id === "companies" && (
                <span
                  className={`font-mono text-xs tabular-nums ${
                    active ? "text-[#DBEAFE]" : "text-[#94A3B8]"
                  }`}
                >
                  {companyCount}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {/* Nút tải trọn bộ mã nguồn gốc (chỉ hiển thị trên chế độ xem trước web) */}
      {runtimeMode === "browser-preview" && (
        <div className="border-t border-white/10 px-3 py-3">
          <a
            href="/api/download/full"
            download="TaxCap-Suite-Source-Full.zip"
            className="flex w-full items-center justify-center gap-2 rounded-lg border border-[#3B82F6]/40 bg-[#0B6BCB]/20 px-3 py-2 text-xs font-semibold text-[#93C5FD] transition-colors hover:bg-[#0B6BCB]/35 hover:text-white whitespace-nowrap"
          >
            <Download className="h-3.5 w-3.5 shrink-0" />
            <span>Tải trọn bộ Source (.zip)</span>
          </a>
        </div>
      )}

      {/* Khối thông tin bản quyền cuối thanh điều hướng (chữ thuần, sắc nét) */}
      <div className="border-t border-white/10 px-5 py-4 text-xs">
        <div className="truncate font-semibold text-white">{userName}</div>
        <div className="mt-1 flex items-center gap-1.5 text-[#94A3B8] tabular-nums">
          <span>{expiresLabel}</span>
          <span aria-hidden="true">·</span>
          <span className="font-mono text-[11px] text-[#CBD5E1]">{licenseStatus.deviceId}</span>
        </div>
      </div>
    </aside>
  );
};
