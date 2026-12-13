import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { CapacityReview } from "./BlueprintAssistant";
import { appendExample, CRAFT_PRESETS } from "./BlueprintStepIntake";

describe("engineering review", () => {
  it("preserves a custom request and never duplicates the same example", () => {
    const [first, second] = CRAFT_PRESETS;
    const text = appendExample("我已有的工艺", first.prompt);
    expect(text).toBe("我已有的工艺\n" + first.prompt);
    expect(appendExample(text, first.prompt)).toBe(text);
    expect(appendExample(first.prompt, second.prompt)).toBe(second.prompt);
  });

  it("uses the actual station, step and decision from the review", () => {
    const html = renderToStaticMarkup(<CapacityReview busy={false}
      onScope={vi.fn()} onClose={vi.fn()} onLocate={vi.fn()}
      data={{kind:"clarify", message:"", questions:["如何选位？"], review:{
        rule:"tool-capacity/1", base_hash:"v1", scope:"position", station:"ST09", step:27,
        findings:[{title:"位置编号",detail:"站号已占用"}],
      }}} />);
    expect(html).toContain("ST09 · 扩展前核对");
    expect(html).toContain("查看第 27 步");
    expect(html).toContain("站号已占用");
    expect(html).toContain('aria-pressed="true">只加存放位置');
    expect(html).toContain("如何选位？");
    expect(html).not.toContain("应用变更");
  });
});
