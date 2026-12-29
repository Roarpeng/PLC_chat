import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { CodesysExportResult } from "../state/stationWorkspace";
import { codesysDownloadUrl } from "../state/stationWorkspace";
import { GATEWAY_BASE } from "../lib/plcGateway";
import { CodesysExportPanel } from "./CodesysExportPanel";

describe("CodesysExportPanel", () => {
  it("explicitly discloses L1 delivery level and AF_ReadSysTime stub warning", () => {
    const html = renderToStaticMarkup(
      <CodesysExportPanel projectId="prj-1" specHash="abc123" onError={vi.fn()} />,
    );
    expect(html).toContain("L1");
    expect(html).toContain("AF_ReadSysTime");
    expect(html).toContain("DT#1970-01-01-00:00:00");
    expect(html).toContain("SysTimeRtc");
    expect(html).toContain("编译 CODESYS V3.5 (L1)");
  });

  it("renders helpers_only scope label, full_st_static summary, and sys_time_dependency callers", () => {
    const sampleResult: CodesysExportResult = {
      manifest: {
        brand: "openControl",
        target: "codesys_v3.5",
        delivery_level: "L1",
        ide_compiled: false,
        import_hint: "Import project.xml",
        duts: ["UDT_AF_Alarm"],
        gvls: ["GVL_IO"],
        pous: ["PRG_AF_Main"],
        sys_time_dependency: {
          uses_sys_time: true,
          callers: ["FB_AF_Alarm", "FB_AF_BatteryMon"],
          severity: "warning",
        },
        verification: {
          tc6_deep: { passed: true, errors: [] },
          full_st_static: {
            checked: true,
            passed: true,
            scope: "full_bundle",
            engine: "opencontrol_st_static_analyzer",
            files_checked: 79,
            error_count: 0,
            errors: [],
          },
          ironplc: {
            checked: true,
            passed: true,
            version: "0.241.0",
            scope: "helpers_only",
          },
        },
      },
      lint_report: { passed: true, violations: [] },
      alarm_count: 2,
      file_count: 85,
      files: ["generated/codesys/project.xml"],
    };
    const html = renderToStaticMarkup(
      <CodesysExportPanel
        projectId="prj-1"
        specHash="abc123"
        onError={vi.fn()}
        initialResult={sampleResult}
      />,
    );
    expect(html).toContain("全量 ST (79 文件) 通过");
    expect(html).toContain("仅辅助函数 (helpers_only)");
    expect(html).toContain("FB_AF_Alarm、FB_AF_BatteryMon");
    expect(html).toContain(`href="${codesysDownloadUrl("prj-1")}"`);
    expect(codesysDownloadUrl("prj/1")).toBe(
      `${GATEWAY_BASE}/api/v1/plc/af-workspace/projects/prj%2F1/export/codesys/download`,
    );
  });

  it("gates ZIP download and renders violation details when lint or static verification fails (H-G5)", () => {
    const failedResult: CodesysExportResult = {
      manifest: {
        brand: "openControl",
        target: "codesys_v3.5",
        delivery_level: "L1",
        ide_compiled: false,
        import_hint: "Import project.xml",
        duts: [],
        gvls: [],
        pous: ["PRG_AF_Main"],
        verification: {
          tc6_deep: { passed: false, errors: ["POU 引用缺失"] },
          full_st_static: {
            checked: true,
            passed: false,
            files_checked: 10,
            error_count: 1,
            errors: ["ST01_Sequence.st:12 未闭合 IF"],
          },
        },
      },
      lint_report: {
        passed: false,
        violations: [{ rule: "CDS-02", where: "PRG_AF_Main", message: "禁止直接写安全输出" }],
      },
      alarm_count: 0,
      file_count: 10,
      files: ["generated/codesys/project.xml"],
    };
    const html = renderToStaticMarkup(
      <CodesysExportPanel
        projectId="prj-1"
        specHash="abc123"
        onError={vi.fn()}
        initialResult={failedResult}
      />,
    );
    expect(html).not.toContain('download=""');
    expect(html).toContain("存在校验错误，已阻止下载");
    expect(html).toContain("CDS-02");
    expect(html).toContain("禁止直接写安全输出");
    expect(html).toContain("POU 引用缺失");
    expect(html).toContain("ST01_Sequence.st:12 未闭合 IF");
  });
});
