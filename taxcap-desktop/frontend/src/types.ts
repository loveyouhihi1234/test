export type NavSection = "hddt" | "hoso" | "companies" | "settings";

export type RiskLevel = "green" | "yellow" | "red";

export type InvoiceKind = "purchase" | "sale";

export type InvoiceKindSelection = InvoiceKind | "both";

export type InvoiceForm = "hddt" | "pos";

export type HosoSource = "dvc" | "tdt";

export interface HardwareProfile {
  osLabel: string;
  cpuModelRaw: string;
  cpuArch: string;
  cpuThreads: number;
  ramGb: number;
  diskGb: number;
  deviceLabel: string;
  seed: string;
  hasHardwareSignal: boolean;
}

export interface LicenseState {
  licenseKey: string;
  licenseApiUrl: string;
  userName: string;
  status: string;
  expiresAt: string;
  maxDevices: number;
  deviceCount: number;
  maxMst: number;
  mstList: string[];
  dailyLimit: number;
  baseUsedToday: number;
  usedDate: string;
  totalSolved: number;
  captchaCount: number;
  hddtCount: number;
  hosoCount: number;
  pendingUsageDelta: number;
  pendingHddtDelta: number;
  pendingHosoDelta: number;
  verifiedAt: number;
  cacheExpiresAt: number;
  lastVerifyOk: boolean;
  lastError: string;
  lastReason: string;
}

export interface LicenseEvaluation {
  unlocked: boolean;
  needsRefresh: boolean;
  clockTampered: boolean;
  reason: string;
  message: string;
  effectiveUsedToday: number;
  remainingToday: number | null;
  msUntilRefresh: number;
}

export interface LicenseStatusPayload {
  ok: boolean;
  deviceId: string;
  deviceLabel: string;
  profile: HardwareProfile;
  license: LicenseState;
  evaluation: LicenseEvaluation;
  defaultApiUrl: string;
  apiUrlLocked: boolean;
  message?: string;
}

export interface CompanyRecord {
  mst: string;
  name: string;
  entityType: "DN" | "HKD";
  hddtUsername: string;
  hasHddtPassword: boolean;
  dvcUsername: string;
  hasDvcPassword: boolean;
  webviewProfileDir: string;
  notes: string;
  lastSyncAt: number;
  createdAt: number;
  updatedAt: number;
}

export interface CompanySaveInput {
  mst: string;
  name: string;
  entityType: "DN" | "HKD";
  hddtUsername: string;
  hddtPassword?: string;
  dvcUsername: string;
  dvcPassword?: string;
  notes?: string;
}

export interface InvoiceRow {
  id: string;
  mstCty: string;
  kind: InvoiceKind;
  form: InvoiceForm;
  khmshdon: string;
  khhdon: string;
  shdon: string;
  tdlap: string;
  partnerMst: string;
  partnerName: string;
  tgtcthue: number;
  tgtthue: number;
  tgtttbso: number;
  tthai: number;
  ttxly: number;
  accountCode: "1111" | "331";
  riskLevel: RiskLevel;
  riskReasons: string[];
  xmlPath?: string;
  htmlPath?: string;
  pdfPath?: string;
}

export type HosoKind = "hoso" | "thongbao";

export interface HosoRowKindStatus {
  state: "idle" | "loading" | "ok" | "warn" | "error";
  text: string;
}

export interface HosoRow {
  id: string;
  maHoSo?: string;
  maGiaoDich: string;
  loai?: string;
  soThongBao: string;
  tenToKhai: string;
  maToKhai: string;
  kyKeKhai: string;
  ngayNop: string;
  trangThai: string;
  source: HosoSource;
  page: number;
  hasThongBao: boolean;
  hosoFiles?: string[];
  thongbaoFiles?: string[];
}

export interface HosoToKhaiOption {
  value: string;
  label: string;
}

export interface HosoSearchResult {
  ok: boolean;
  code?: string;
  requiresWebview?: boolean;
  rows?: HosoRow[];
  total?: number;
  stopped?: boolean;
  companyName?: string;
  toKhai?: HosoToKhaiOption[];
  message: string;
  sessionStatuses?: SessionStatusMap;
}

export interface HosoDownloadResult {
  ok: boolean;
  code?: string;
  requiresWebview?: boolean;
  stopped?: boolean;
  processedCount?: number;
  downloadedFiles?: number;
  errorCount?: number;
  outputDir?: string;
  savedPaths?: string[];
  rowResults?: Array<{
    id: string;
    maGiaoDich: string;
    kinds: Partial<Record<HosoKind, { state: HosoRowKindStatus["state"]; text: string }>>;
  }>;
  message: string;
  sessionStatuses?: SessionStatusMap;
}

export interface HosoBatchOptions {
  selectedMsts: string[];
  source: HosoSource;
  fromDate: string;
  toDate: string;
  maToKhai: string;
  kinds: HosoKind[];
  acceptedOnly: boolean;
}

export interface AppSettings {
  outputDir: string;
  onnxModelPath: string;
  pdfScaleMode: "fixed_53" | "auto_fit";
  pdfFixedScale: number;
  pdfWorkerCount: number;
  pdfInsertBlankDuplex: boolean;
  patientMode: boolean;
  delayMs: number;
  bgImageCached: boolean;
  signImageCached: boolean;
}

export interface AssetStatus {
  assetsDir: string;
  onnxReady: boolean;
  onnxPath: string;
  bgImageReady: boolean;
  bgImagePath: string;
  signImageReady: boolean;
  signImagePath: string;
}

export type AuthPortal = "hddt" | "dvc" | "tdt";

export interface PortalSessionPublic {
  mst: string;
  portal: AuthPortal;
  layer: 1 | 2 | 3;
  authenticated: boolean;
  expired: boolean;
  hasJwt: boolean;
  cookieCount: number;
  expiresAtMs: number;
  updatedAtMs: number;
  accountLabel: string;
}

export type SessionStatusMap = Record<string, Partial<Record<AuthPortal, PortalSessionPublic>>>;

export interface CaptchaSolverStatus {
  ok: boolean;
  svg: {
    ready: boolean;
    templateCount: number;
    signatureCount: number;
  };
  onnx: {
    ready: boolean;
    modelReady: boolean;
    modelPath: string;
    charsetReady: boolean;
    charsetLength: number;
    runtimeReady: boolean;
  };
}

export interface AuthActionResult {
  ok: boolean;
  code?: string;
  layer?: number;
  requiresWebview?: boolean;
  message: string;
  sessionStatuses?: SessionStatusMap;
}

export interface BootstrapPayload {
  ok: boolean;
  appName: string;
  appVersion: string;
  dpapiBackend: string;
  runtimeMode: "pywebview" | "browser-preview";
  licenseStatus: LicenseStatusPayload;
  settings: AppSettings;
  companies: CompanyRecord[];
  assets: AssetStatus;
  sessionStatuses?: SessionStatusMap;
  captchaSolver?: CaptchaSolverStatus;
}

export interface HddtRunOptions {
  selectedMsts: string[];
  fromDate: string;
  toDate: string;
  kind: InvoiceKindSelection;
  form: InvoiceForm;
  adjOnly: boolean;
  exportExcel: boolean;
  exportXml: boolean;
  exportHtml: boolean;
  exportPdf: boolean;
  mergePdf: boolean;
  pdfScaleMode: "fixed_53" | "auto_fit";
  pdfInsertBlankDuplex: boolean;
}

export interface BatchProgressItem {
  mst: string;
  name: string;
  status: "pending" | "queued" | "running" | "done" | "attention" | "stopped";
  layer?: number;
  requiresWebview?: boolean;
  downloadedCount: number;
  redCount: number;
  note: string;
  outputDir?: string;
  sheetCount?: number;
  mergedPdfPages?: number;
  statusChangedCount?: number;
}

export interface BatchStartResult {
  ok: boolean;
  batchId?: string;
  total?: number;
  message?: string;
}
