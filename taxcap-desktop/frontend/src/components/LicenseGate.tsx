import React, { useState } from "react";
import { Check, Copy, Download, KeyRound } from "lucide-react";
import type { LicenseStatusPayload } from "../types";
import { BrandEmblem } from "./Sidebar";

interface LicenseGateProps {
  licenseStatus: LicenseStatusPayload;
  runtimeMode: "pywebview" | "browser-preview";
  onActivate: (licenseKey: string) => Promise<LicenseStatusPayload>;
}

export const LicenseGate: React.FC<LicenseGateProps> = ({
  licenseStatus,
  runtimeMode,
  onActivate,
}) => {
  const [keyInput, setKeyInput] = useState(licenseStatus.license.licenseKey || "");
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [errorMsg, setErrorMsg] = useState(
    licenseStatus.evaluation.reason !== "UNACTIVATED" ? licenseStatus.evaluation.message : "",
  );

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = keyInput.trim().toUpperCase();
    if (!cleaned) {
      setErrorMsg("Vui lòng nhập Mã kích hoạt trước khi tiếp tục.");
      return;
    }
    setBusy(true);
    setErrorMsg("");
    try {
      const res = await onActivate(cleaned);
      if (!res.ok) {
        setErrorMsg(res.message || res.evaluation?.message || "Mã kích hoạt không hợp lệ.");
      }
    } finally {
      setBusy(false);
    }
  };

  const handleCopyHwid = async () => {
    try {
      await navigator.clipboard.writeText(licenseStatus.deviceId);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  const p = licenseStatus.profile;

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#EEF2F7] px-6 py-10">
      <div className="grid w-full max-w-5xl grid-cols-1 overflow-hidden rounded-2xl border border-[#CBD5E1] bg-white shadow-[0_20px_50px_rgba(15,23,42,0.10)] lg:grid-cols-12">
        {/* Cột trái: Bảng thương hiệu Executive Dark-Ink & Thông số HWID */}
        <div className="taxcap-ink-grid flex flex-col justify-between p-9 text-[#E2E8F0] lg:col-span-6">
          <div>
            <div className="flex items-center gap-3">
              <BrandEmblem className="h-9 w-9 shrink-0" />
              <span className="text-[17px] font-bold tracking-tight text-white">TaxCap Desktop</span>
            </div>

            <h1 className="mt-7 text-[26px] leading-snug font-bold tracking-tight text-white [text-wrap:balance]">
              Trạm xử lý Hóa đơn điện tử &amp; Hồ sơ thuế cho doanh nghiệp đa MST
            </h1>

            <p className="mt-3 text-sm leading-relaxed text-[#94A3B8]">
              Dùng chung mã bản quyền và mã phần cứng HWID với Extension TaxCap Captcha. Cài đặt song song
              trên cùng một máy Windows chỉ tính đúng một thiết bị.
            </p>

            <ol className="mt-7 space-y-3 border-t border-white/10 pt-6 text-[13px] text-[#CBD5E1]">
              <li className="flex gap-3">
                <span className="font-mono font-semibold text-[#60A5FA] tabular-nums">01.</span>
                <span>Đồng bộ thông minh 2 bước SQLite &amp; đối chiếu lệch tiền JSON/XML 3 màu rủi ro.</span>
              </li>
              <li className="flex gap-3">
                <span className="font-mono font-semibold text-[#60A5FA] tabular-nums">02.</span>
                <span>In PDF bản thể hiện nền Trống đồng 53% / Auto-Fit &amp; gộp PDF kẹp sổ có Bookmarks.</span>
              </li>
              <li className="flex gap-3">
                <span className="font-mono font-semibold text-[#60A5FA] tabular-nums">03.</span>
                <span>Kho công ty Multi-MST mã hóa mật khẩu bằng Windows DPAPI &amp; xuất Excel 11 sheet.</span>
              </li>
            </ol>
          </div>

          {/* Khối hiển thị mã HWID phần cứng khớp 100% Chrome Extension */}
          <div className="mt-8 rounded-xl border border-white/12 bg-white/5 p-4">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11.5px] font-medium text-[#94A3B8]">
                Mã thiết bị phần cứng gửi Google Sheets (HWID)
              </span>
              <button
                type="button"
                onClick={handleCopyHwid}
                className="inline-flex items-center gap-1 rounded-md border border-white/15 bg-white/8 px-2.5 py-1 text-[11.5px] font-medium text-[#E2E8F0] transition-colors hover:bg-white/15 whitespace-nowrap"
              >
                {copied ? <Check className="h-3 w-3 text-[#4ADE80]" /> : <Copy className="h-3 w-3" />}
                {copied ? "Đã chép" : "Sao chép"}
              </button>
            </div>
            <div className="mt-1.5 font-mono text-lg font-bold tracking-wide text-[#60A5FA] tabular-nums">
              {licenseStatus.deviceId}
            </div>
            <div className="mt-1 text-xs text-[#CBD5E1]">{licenseStatus.deviceLabel}</div>
          </div>
        </div>

        {/* Cột phải: Form kích hoạt bản quyền Google Sheets */}
        <div className="flex flex-col justify-between p-9 lg:col-span-6">
          <div>
            <div className="text-xs font-semibold text-[#0B6BCB]">Bản quyền hợp nhất · Google Sheets</div>
            <h2 className="mt-2 text-2xl font-bold tracking-tight text-[#0F172A]">
              Kích hoạt ứng dụng kế toán
            </h2>
            <p className="mt-2 text-sm leading-relaxed text-[#475569]">
              Nhập mã kích hoạt đã cấp để mở khóa toàn bộ phân hệ tải Hóa đơn điện tử, Hồ sơ thuế DVC và
              Kho Multi-MST.
            </p>

            <form onSubmit={handleSubmit} className="mt-7 space-y-4">
              <div>
                <label htmlFor="desktop-license-key" className="block text-[13px] font-semibold text-[#334155]">
                  Mã kích hoạt
                </label>
                <div className="relative mt-1.5">
                  <KeyRound
                    aria-hidden="true"
                    className="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-[#94A3B8]"
                  />
                  <input
                    id="desktop-license-key"
                    type="text"
                    value={keyInput}
                    onChange={(e) => setKeyInput(e.target.value)}
                    placeholder="Ví dụ: TC-MINH-8F2A"
                    autoComplete="off"
                    className="h-11 w-full rounded-lg border border-[#CBD5E1] bg-white pr-3.5 pl-10 font-mono text-sm uppercase tracking-wider text-[#0F172A] transition-colors focus:border-[#0B6BCB] focus:outline-none focus:ring-2 focus:ring-[#0B6BCB]/20"
                  />
                </div>
              </div>

              {errorMsg && (
                <div
                  role="alert"
                  className="rounded-lg border border-[#FECACA] bg-[#FEF2F2] px-3.5 py-2.5 text-[13px] font-medium text-[#DC2626]"
                >
                  {errorMsg}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <button
                  type="submit"
                  disabled={busy}
                  className="inline-flex h-11 items-center justify-center rounded-lg bg-[#0B6BCB] px-6 text-sm font-semibold text-white shadow-[0_1px_2px_rgba(11,107,203,0.28)] transition-colors hover:bg-[#0958A8] disabled:opacity-55 whitespace-nowrap"
                >
                  {busy ? "Đang xác thực Google Sheets..." : "Kích hoạt & Mở khóa"}
                </button>

                {runtimeMode === "browser-preview" && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      setErrorMsg("");
                      try {
                        await onActivate("TC-PREVIEW-DEMO");
                      } finally {
                        setBusy(false);
                      }
                    }}
                    className="inline-flex h-11 items-center justify-center rounded-lg border border-[#CBD5E1] bg-white px-4 text-sm font-semibold text-[#0F172A] transition-colors hover:bg-[#F8FAFC] whitespace-nowrap"
                  >
                    Mở chế độ xem trước
                  </button>
                )}
              </div>
            </form>

            {/* Chi tiết 4 thành phần phần cứng để đối chiếu với Extension */}
            <dl className="mt-8 grid grid-cols-2 gap-x-6 gap-y-3 border-t border-[#E2E8F0] pt-6 text-xs">
              <div>
                <dt className="text-[#64748B]">Hệ điều hành</dt>
                <dd className="mt-0.5 font-mono font-semibold text-[#0F172A]">{p.osLabel}</dd>
              </div>
              <div>
                <dt className="text-[#64748B]">Kiến trúc &amp; Luồng CPU</dt>
                <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">
                  {p.cpuArch} · {p.cpuThreads}T
                </dd>
              </div>
              <div>
                <dt className="text-[#64748B]">RAM vật lý</dt>
                <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">{p.ramGb} GB</dd>
              </div>
              <div>
                <dt className="text-[#64748B]">Ổ cứng cố định</dt>
                <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">{p.diskGb} GB</dd>
              </div>
            </dl>
          </div>

          <div className="mt-6 space-y-3 border-t border-[#F1F5F9] pt-4 text-[11.5px] leading-relaxed text-[#64748B]">
            {runtimeMode === "browser-preview" && (
              <div className="rounded-lg border border-[#DBEAFE] bg-[#F8FAFC] p-3">
                <div className="font-semibold text-[#0F172A]">
                  Tải mã nguồn gốc về máy Windows chạy thử (chưa đóng gói .exe)
                </div>
                <div className="mt-2.5 grid grid-cols-2 gap-2">
                  <a
                    href="/api/download/full"
                    download="TaxCap-Suite-Source-Full.zip"
                    className="col-span-2 inline-flex h-8.5 items-center justify-center gap-1.5 rounded-md bg-[#0B6BCB] px-3 text-xs font-semibold text-white transition-colors hover:bg-[#0958A8] whitespace-nowrap"
                  >
                    <Download className="h-3.5 w-3.5" />
                    Tải trọn bộ Source: Desktop + Extension (.zip)
                  </a>
                  <a
                    href="/api/download/desktop"
                    download="TaxCap-Desktop-Source.zip"
                    className="inline-flex h-8 items-center justify-center rounded-md border border-[#CBD5E1] bg-white px-2.5 text-xs font-medium text-[#0F172A] hover:bg-[#F1F5F9] whitespace-nowrap"
                  >
                    Chỉ Desktop (.zip)
                  </a>
                  <a
                    href="/api/download/extension"
                    download="TaxCap-Captcha-Extension.zip"
                    className="inline-flex h-8 items-center justify-center rounded-md border border-[#CBD5E1] bg-white px-2.5 text-xs font-medium text-[#0F172A] hover:bg-[#F1F5F9] whitespace-nowrap"
                  >
                    Chỉ Extension (.zip)
                  </a>
                </div>
              </div>
            )}
            <div>
              Đồng bộ bản quyền định kỳ 15 phút/lần · Hỗ trợ làm việc offline tối đa 24 giờ sau khi xác thực.
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
