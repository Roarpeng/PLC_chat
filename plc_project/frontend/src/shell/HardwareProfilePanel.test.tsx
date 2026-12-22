import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { HardwareProfilePanel } from "./HardwareProfilePanel";

describe("HardwareProfilePanel", () => {
  it("renders isolated safety channel binding zone and fit check CTA", () => {
    const html = renderToStaticMarkup(
      <HardwareProfilePanel projectId="prj-1" specHash="abc123" onError={vi.fn()} />,
    );
    expect(html).toContain("Safety.EStopOk");
    expect(html).toContain("AF-05 / AF-16 只读隔离");
    expect(html).toContain("保存并执行 Fit Check");
  });
});
