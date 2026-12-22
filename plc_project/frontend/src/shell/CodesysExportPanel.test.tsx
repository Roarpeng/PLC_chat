import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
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
});
