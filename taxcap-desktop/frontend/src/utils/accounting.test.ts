import test from "node:test";
import assert from "node:assert/strict";
import {
  computeInvoiceKpis,
  filterInvoices,
  formatDateVn,
  formatVnd,
  generatePreviewInvoices,
  getDatePresetRange,
  getHosoDatePresets,
  normalizeMst,
  validateHosoDateRange,
  validateMax12Months,
} from "./accounting";

test("normalizeMst strips -ql and formats 13-digit branch MST", () => {
  assert.equal(normalizeMst(" 0101234567 -QL "), "0101234567");
  assert.equal(normalizeMst("0101234567001"), "0101234567-001");
  assert.equal(normalizeMst("0101234567-001"), "0101234567-001");
  assert.equal(normalizeMst("abc"), "");
});

test("date presets and 12-month validator behave accurately", () => {
  const anchor = new Date("2025-07-15T00:00:00Z");
  assert.deepEqual(getDatePresetRange("this_month", anchor), {
    fromDate: "2025-07-01",
    toDate: "2025-07-31",
  });
  assert.deepEqual(getDatePresetRange("last_month", anchor), {
    fromDate: "2025-06-01",
    toDate: "2025-06-30",
  });
  assert.deepEqual(getDatePresetRange("this_quarter", anchor), {
    fromDate: "2025-07-01",
    toDate: "2025-09-30",
  });
  assert.deepEqual(getDatePresetRange("last_quarter", anchor), {
    fromDate: "2025-04-01",
    toDate: "2025-06-30",
  });

  assert.equal(validateMax12Months("2025-01-01", "2025-12-31").ok, true);
  assert.equal(validateMax12Months("2024-01-01", "2025-12-31").ok, false);
  assert.equal(validateMax12Months("2025-08-01", "2025-07-01").ok, false);
});

test("5,000-row virtualized dataset generates deterministic KPIs and fast filtering", () => {
  const rows = generatePreviewInvoices("0101234567", 5000);
  assert.equal(rows.length, 5000);

  const kpi = computeInvoiceKpis(rows);
  assert.equal(kpi.totalCount, 5000);
  assert.equal(kpi.greenCount + kpi.yellowCount + kpi.redCount, 5000);
  assert.ok(kpi.redCount > 0);
  assert.ok(kpi.yellowCount > 0);
  assert.ok(kpi.greenCount > 0);

  const reds = filterInvoices(rows, "red", "");
  assert.equal(reds.length, kpi.redCount);

  const searched = filterInvoices(rows, "all", "Hồng Hà");
  assert.ok(searched.length > 0);
  assert.ok(searched.every((r) => r.partnerName.includes("Hồng Hà")));

  assert.equal(formatDateVn("2025-07-15"), "15/07/2025");
  assert.equal(formatVnd(15000000).replace(/\./g, ""), "15000000");
});

test("HoSoThue date presets and 01/07/2025 source boundary validation work accurately", () => {
  const anchor = new Date("2025-11-20T00:00:00Z");
  const dvcPresets = getHosoDatePresets("dvc", anchor);
  assert.equal(dvcPresets.length, 4);
  assert.equal(dvcPresets.find((p) => p.key === "thisYear")?.fromDate, "2025-07-01");
  assert.equal(dvcPresets.find((p) => p.key === "thisYear")?.toDate, "2025-11-20");

  const tdtPresets = getHosoDatePresets("tdt", anchor);
  assert.equal(tdtPresets.length, 4);
  assert.equal(tdtPresets[0].fromDate, "2025-01-01");
  assert.equal(tdtPresets[0].toDate, "2025-06-30");

  assert.equal(validateHosoDateRange("dvc", "2025-07-01", "2025-11-20", "2025-11-20").ok, true);
  assert.equal(validateHosoDateRange("dvc", "2025-06-30", "2025-08-01", "2025-11-20").ok, false);
  assert.equal(validateHosoDateRange("tdt", "2025-01-01", "2025-06-30", "2025-11-20").ok, true);
  assert.equal(validateHosoDateRange("tdt", "2025-01-01", "2025-07-01", "2025-11-20").ok, false);
});
