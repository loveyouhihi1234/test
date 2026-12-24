import React, { useState } from "react";
import { Check, Copy, Cpu, Download, FolderCog, ShieldCheck } from "lucide-react";
import type { AppSettings, AssetStatus, LicenseStatusPayload } from "../types";

interface SettingsViewProps {
  licenseStatus: LicenseStatusPayload;
  settings: AppSettings;
  assets: AssetStatus;
  runtimeMode?: "pywebview" | "browser-preview";
  onRefreshLicense: () => Promise<void>;
  onDeactivateLicense: () => Promise<void>;
  onSaveSettings: (patch: Partial<AppSettings>) => Promise<void>;
  onPickOutputDir: () => Promise<string | null>;
  onPickOnnxModel: () => Promise<string | null>;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  licenseStatus,
  settings,
  assets,
  runtimeMode = "pywebview",
  onRefreshLicense,
  onDeactivateLicense,
  onSaveSettings,
  onPickOutputDir,
  onPickOnnxModel,
}) => {
  const [outputDir, setOutputDir] = useState(settings.outputDir);
  const [onnxPath, setOnnxPath] = useState(settings.onnxModelPath || assets.onnxPath || "");
  const [pdfScaleMode, setPdfScaleMode] = useState<"fixed_53" | "auto_fit">(settings.pdfScaleMode);
  const [pdfWorkerCount, setPdfWorkerCount] = useState(settings.pdfWorkerCount);
  const [pdfInsertBlankDuplex, setPdfInsertBlankDuplex] = useState(settings.pdfInsertBlankDuplex);
  const [patientMode, setPatientMode] = useState(settings.patientMode);
  const [statusMsg, setStatusMsg] = useState("");
  const [syncingLic, setSyncingLic] = useState(false);
  const [copiedHwid, setCopiedHwid] = useState(false);

  const lic = licenseStatus.license;
  const prof = licenseStatus.profile;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    await onSaveSettings({
      outputDir: outputDir.trim() || settings.outputDir,
      onnxModelPath: onnxPath.trim(),
      pdfScaleMode,
      pdfWorkerCount,
      pdfInsertBlankDuplex,
      patientMode,
    });
    setStatusMsg("Đã lưu cấu hình cục bộ vào SQLite.");
  };

  const handleCopyHwid = async () => {
    try {
      await navigator.clipboard.writeText(licenseStatus.deviceId);
      setCopiedHwid(true);
      window.setTimeout(() => setCopiedHwid(false), 1800);
    } catch {
      setCopiedHwid(false);
    }
  };

  return (
    <div className="mx-auto grid w-full max-w-[1440px] grid-cols-1 gap-6 p-6 lg:grid-cols-12">
      {/* Cột trái: Bản quyền & Đối chiếu HWID 100% Chrome */}
      <div className="space-y-6 lg:col-span-6">
        <section className="rounded-xl border border-[#E2E8F0] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between border-b border-[#F1F5F9] pb-3.5">
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
                <ShieldCheck className="h-4.5 w-4.5" />
              </span>
              <div>
                <h2 className="text-sm font-bold text-[#0F172A]">Bản quyền dùng chung Google Sheets</h2>
                <p className="mt-0.5 text-xs text-[#64748B]">
                  {lic.userName || "—"} · <span className="font-mono font-medium text-[#0B6BCB]">{lic.licenseKey || "—"}</span>
                </p>
              </div>
            </div>
            <span className="text-xs font-semibold text-[#16A34A]">Đang hoạt động</span>
          </div>

          <dl className="mt-4 grid grid-cols-2 gap-4 text-xs">
            <div>
              <dt className="text-[#64748B]">Hạn sử dụng</dt>
              <dd className="mt-0.5 font-mono font-semibold text-[#0F172A]">
                {!lic.expiresAt || lic.expiresAt === "FOREVER" ? "Vĩnh viễn" : lic.expiresAt}
              </dd>
            </div>
            <div>
              <dt className="text-[#64748B]">Thiết bị đã gắn</dt>
              <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">
                {lic.deviceCount}/{lic.maxDevices} máy
              </dd>
            </div>
            <div>
              <dt className="text-[#64748B]">Giới hạn MST</dt>
              <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">
                {lic.maxMst > 0 ? `${lic.mstList.length}/${lic.maxMst} MST` : "Không giới hạn"}
              </dd>
            </div>
            <div>
              <dt className="text-[#64748B]">Lượt dùng hôm nay</dt>
              <dd className="mt-0.5 font-mono font-semibold text-[#0F172A] tabular-nums">
                {lic.dailyLimit > 0
                  ? `${licenseStatus.evaluation.effectiveUsedToday}/${lic.dailyLimit}`
                  : `${licenseStatus.evaluation.effectiveUsedToday} (Không giới hạn)`}
              </dd>
            </div>
          </dl>

          <div className="mt-5 flex items-center gap-2.5 border-t border-[#F1F5F9] pt-4">
            <button
              type="button"
              disabled={syncingLic}
              onClick={async () => {
                setSyncingLic(true);
                try {
                  await onRefreshLicense();
                  setStatusMsg("Đã đồng bộ trạng thái bản quyền từ Google Sheets.");
                } finally {
                  setSyncingLic(false);
                }
              }}
              className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-4 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC] disabled:opacity-50"
            >
              {syncingLic ? "Đang đồng bộ..." : "Đồng bộ ngay"}
            </button>
            <button
              type="button"
              onClick={onDeactivateLicense}
              className="h-9 rounded-lg border border-[#FECACA] bg-white px-4 text-xs font-semibold text-[#DC2626] hover:bg-[#FEF2F2]"
            >
              Đăng xuất key
            </button>
          </div>
        </section>

        {/* Bảng chẩn đoán HWID 6 trường */}
        <section className="rounded-xl border border-[#E2E8F0] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-start justify-between gap-3">
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#F1F5F9] text-[#0F172A]">
                <Cpu className="h-4.5 w-4.5" />
              </span>
              <div>
                <h2 className="text-sm font-bold text-[#0F172A]">Đối chiếu mã phần cứng HWID với Extension</h2>
                <p className="mt-0.5 text-xs text-[#64748B]">
                  SHA-256 trên 6 trường chuẩn hóa · chạy <code className="font-mono text-[#0F172A]">python tools/verify_hwid.py</code> để đối chiếu.
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={handleCopyHwid}
              className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-md border border-[#CBD5E1] bg-white px-2.5 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
            >
              {copiedHwid ? <Check className="h-3.5 w-3.5 text-[#16A34A]" /> : <Copy className="h-3.5 w-3.5 text-[#64748B]" />}
              {copiedHwid ? "Đã chép" : "Chép HWID"}
            </button>
          </div>

          <div className="mt-4 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <tbody className="divide-y divide-[#F1F5F9]">
                <tr>
                  <td className="py-2 text-[#64748B]">Mã thiết bị (HWID)</td>
                  <td className="py-2 font-mono font-bold text-[#0B6BCB]">{licenseStatus.deviceId}</td>
                </tr>
                <tr>
                  <td className="py-2 text-[#64748B]">Nhãn hiển thị</td>
                  <td className="py-2 font-medium text-[#0F172A]">{licenseStatus.deviceLabel}</td>
                </tr>
                <tr>
                  <td className="py-2 text-[#64748B]">OS · Arch · Threads</td>
                  <td className="py-2 font-mono text-[#0F172A] tabular-nums">
                    {prof.osLabel} · {prof.cpuArch} · {prof.cpuThreads}T
                  </td>
                </tr>
                <tr>
                  <td className="py-2 text-[#64748B]">CPU Model</td>
                  <td className="py-2 font-mono text-[#0F172A]">{prof.cpuModelRaw || "—"}</td>
                </tr>
                <tr>
                  <td className="py-2 text-[#64748B]">RAM / Ổ cứng cố định</td>
                  <td className="py-2 font-mono text-[#0F172A] tabular-nums">
                    {prof.ramGb} GB RAM · {prof.diskGb} GB Fixed Disk
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        {/* Khối tải mã nguồn gốc Desktop + Extension về chạy thử trên Windows (chỉ hiện trên web preview) */}
        {runtimeMode === "browser-preview" && (
          <section className="rounded-xl border border-[#BFDBFE] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <div className="flex items-center gap-3 border-b border-[#F1F5F9] pb-3.5">
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
                <Download className="h-4.5 w-4.5" />
              </span>
              <div>
                <h2 className="text-sm font-bold text-[#0F172A]">Tải mã nguồn gốc về máy Windows chạy thử</h2>
                <p className="mt-0.5 text-xs text-[#64748B]">
                  Đầy đủ mã nguồn Python + UI build sẵn + <code className="font-mono text-[#0F172A]">Chay_TaxCap_Desktop.bat</code> &amp; Extension Chrome.
                </p>
              </div>
            </div>

            <div className="mt-4 grid grid-cols-2 gap-2.5">
              <a
                href="/api/download/full"
                download="TaxCap-Suite-Source-Full.zip"
                className="col-span-2 inline-flex h-9 items-center justify-center gap-2 rounded-lg bg-[#0B6BCB] px-4 text-xs font-semibold text-white transition-colors hover:bg-[#0958A8] whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" />
                Tải trọn bộ Source: Desktop + Extension (.zip)
              </a>
              <a
                href="/api/download/desktop"
                download="TaxCap-Desktop-Source.zip"
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg border border-[#CBD5E1] bg-white px-3.5 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
              >
                Chỉ TaxCap Desktop (.zip)
              </a>
              <a
                href="/api/download/extension"
                download="TaxCap-Captcha-Extension.zip"
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg border border-[#CBD5E1] bg-white px-3.5 text-xs font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
              >
                Chỉ Extension Captcha (.zip)
              </a>
            </div>
          </section>
        )}
      </div>

      {/* Cột phải: Tài nguyên nhị phân (ONNX + ảnh nền Trống đồng) & Cài đặt lưu trữ / PDF */}
      <div className="space-y-6 lg:col-span-6">
        <form
          onSubmit={handleSave}
          className="rounded-xl border border-[#E2E8F0] bg-white p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
        >
          <div className="flex items-center gap-3 border-b border-[#F1F5F9] pb-3.5">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#EFF6FF] text-[#0B6BCB]">
              <FolderCog className="h-4.5 w-4.5" />
            </span>
            <div>
              <h2 className="text-sm font-bold text-[#0F172A]">Thư mục lưu, Mô hình ONNX &amp; In PDF Trống đồng</h2>
              <p className="mt-0.5 text-xs text-[#64748B]">
                Cấu hình đường dẫn lưu trữ cục bộ, Worker Pool CDP Edge và cơ chế tự trích xuất ảnh nền.
              </p>
            </div>
          </div>

          <div className="mt-4 space-y-4 text-xs">
            <div>
              <label htmlFor="settings-output-dir" className="block font-semibold text-[#334155]">
                Thư mục gốc lưu kết quả tải về
              </label>
              <div className="mt-1.5 flex gap-2">
                <input
                  id="settings-output-dir"
                  type="text"
                  value={outputDir}
                  onChange={(e) => setOutputDir(e.target.value)}
                  className="h-9 flex-1 rounded-lg border border-[#CBD5E1] px-3 font-mono text-xs focus:border-[#0B6BCB] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const picked = await onPickOutputDir();
                    if (picked) setOutputDir(picked);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-3.5 font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
                >
                  Chọn thư mục
                </button>
              </div>
            </div>

            <div className="border-t border-[#F1F5F9] pt-4">
              <div className="flex items-center justify-between">
                <label htmlFor="settings-onnx-path" className="font-semibold text-[#334155]">
                  Mô hình giải Captcha ONNX (ddddocr_old.onnx)
                </label>
                <span className={assets.onnxReady || onnxPath ? "font-semibold text-[#16A34A]" : "font-semibold text-[#D97706]"}>
                  {assets.onnxReady || onnxPath ? "Đã cấu hình" : "Chưa nạp tệp .onnx"}
                </span>
              </div>
              <p className="mt-1 text-[11.5px] text-[#64748B]">
                Bắt buộc cho giải Captcha ảnh trên cổng DVC / Thuế điện tử (cổng HĐĐT tự giải bằng SVG 2 tầng không cần ONNX).
              </p>
              <div className="mt-2 flex gap-2">
                <input
                  id="settings-onnx-path"
                  type="text"
                  value={onnxPath}
                  onChange={(e) => setOnnxPath(e.target.value)}
                  placeholder="Chọn đường dẫn tệp ddddocr_old.onnx..."
                  className="h-9 flex-1 rounded-lg border border-[#CBD5E1] px-3 font-mono text-xs focus:border-[#0B6BCB] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={async () => {
                    const picked = await onPickOnnxModel();
                    if (picked) setOnnxPath(picked);
                  }}
                  className="h-9 rounded-lg border border-[#CBD5E1] bg-white px-3.5 font-semibold text-[#0F172A] hover:bg-[#F8FAFC] whitespace-nowrap"
                >
                  Nạp tệp ONNX
                </button>
              </div>
            </div>

            {/* Trạng thái tự trích xuất 2 ảnh nền Trống đồng */}
            <div className="rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] p-3.5">
              <div className="font-semibold text-[#0F172A]">
                Kho ảnh nền Trống đồng (tự trích xuất từ gói .zip đầu tiên)
              </div>
              <div className="mt-2 space-y-1 text-[11.5px] text-[#475569]">
                <div className="flex justify-between">
                  <span className="font-mono">viewinvoice-bg.jpg</span>
                  <span className={assets.bgImageReady ? "font-semibold text-[#16A34A]" : "text-[#64748B]"}>
                    {assets.bgImageReady ? "Đã lưu cache cục bộ" : "Chờ tự trích xuất từ ZIP hóa đơn đầu tiên"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="font-mono">sign-check.jpg</span>
                  <span className={assets.signImageReady ? "font-semibold text-[#16A34A]" : "text-[#64748B]"}>
                    {assets.signImageReady ? "Đã lưu cache cục bộ" : "Chờ tự trích xuất từ ZIP hóa đơn đầu tiên"}
                  </span>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 border-t border-[#F1F5F9] pt-4 sm:grid-cols-2">
              <div>
                <label htmlFor="settings-pdf-scale" className="block font-semibold text-[#334155]">
                  Tỷ lệ in PDF Trống đồng mặc định
                </label>
                <select
                  id="settings-pdf-scale"
                  value={pdfScaleMode}
                  onChange={(e) => setPdfScaleMode(e.target.value as "fixed_53" | "auto_fit")}
                  className="mt-1.5 h-9 w-full rounded-lg border border-[#CBD5E1] bg-white pr-8 pl-3 text-xs"
                >
                  <option value="fixed_53">Cố định 53% (1 trang chuẩn)</option>
                  <option value="auto_fit">Auto-Fit theo DOM thực tế</option>
                </select>
              </div>

              <div>
                <label htmlFor="settings-pdf-workers" className="block font-semibold text-[#334155]">
                  Số tab CDP Headless Edge (Pool)
                </label>
                <select
                  id="settings-pdf-workers"
                  value={pdfWorkerCount}
                  onChange={(e) => setPdfWorkerCount(Number(e.target.value))}
                  className="mt-1.5 h-9 w-full rounded-lg border border-[#CBD5E1] bg-white pr-8 pl-3 font-mono text-xs"
                >
                  <option value={2}>2 tab (nhẹ RAM)</option>
                  <option value={3}>3 tab (khuyến nghị)</option>
                  <option value={4}>4 tab (tốc độ cao)</option>
                </select>
              </div>
            </div>

            <div className="flex flex-wrap gap-5 pt-1">
              <label className="inline-flex cursor-pointer items-center gap-2 font-medium text-[#334155]">
                <input
                  type="checkbox"
                  checked={pdfInsertBlankDuplex}
                  onChange={(e) => setPdfInsertBlankDuplex(e.target.checked)}
                  className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                />
                <span>Mặc định chèn trang trắng khi gộp PDF in 2 mặt</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 font-medium text-[#334155]">
                <input
                  type="checkbox"
                  checked={patientMode}
                  onChange={(e) => setPatientMode(e.target.checked)}
                  className="h-4 w-4 rounded border-[#CBD5E1] accent-[#0B6BCB]"
                />
                <span>Chế độ kiên nhẫn (tự chờ &amp; thử lại khi cổng Thuế nghẽn 429)</span>
              </label>
            </div>

            {statusMsg && <div className="font-semibold text-[#16A34A]">{statusMsg}</div>}

            <div className="flex justify-end border-t border-[#F1F5F9] pt-4">
              <button
                type="submit"
                className="h-10 rounded-lg bg-[#0B6BCB] px-5 text-xs font-semibold text-white hover:bg-[#0958A8]"
              >
                Lưu cài đặt
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
};
