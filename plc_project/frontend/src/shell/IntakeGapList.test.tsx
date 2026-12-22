import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { IntakeGapList } from "./IntakeGapList";

describe("IntakeGapList", () => {
  it("shows turn budget and switches cleanly to one-shot redescribe template without auto-repair dead-end", () => {
    const guidedHtml = renderToStaticMarkup(
      <IntakeGapList
        gaps={[
          {
            id: "gap_1",
            domain: "safety",
            question: "急停触发后怎么停机？",
            options: [{ id: "o1", label: "受控停机", value: "stop" }],
          },
        ]}
        busy={false}
        llmUnconfigured={false}
        domainLabel={{ safety: "安全与异常" }}
        explain={(s) => s}
        onSubmit={vi.fn()}
        turnCount={1}
        turnBudget={5}
        interviewMode="guided"
      />,
    );
    expect(guidedHtml).toContain("2/5");
    expect(guidedHtml).toContain("不用逐题问了，我直接描述工位逻辑");
    expect(guidedHtml).not.toContain("自动整理并修复工序");

    const redescribeHtml = renderToStaticMarkup(
      <IntakeGapList
        gaps={[{ id: "gap_redescribe_logic", domain: "stations", question: "请描述工位逻辑", options: [] }]}
        busy={false}
        llmUnconfigured={false}
        domainLabel={{ stations: "物理工位" }}
        explain={(s) => s}
        onSubmit={vi.fn()}
        turnCount={5}
        turnBudget={5}
        interviewMode="redescribe"
      />,
    );
    expect(redescribeHtml).toContain("填入速写模板");
    expect(redescribeHtml).toContain("提交完整工位逻辑");
  });
});
