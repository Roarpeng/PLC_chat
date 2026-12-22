import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { CraftDraftBoard } from "./CraftDraftBoard";
import type { CraftDraft } from "../state/stationWorkspace";

describe("CraftDraftBoard", () => {
  it("renders stations, folded step conditions, gap + buttons, hints, and direct-to-canvas CTA", () => {
    const draft: CraftDraft = {
      schema: "opencontrol-craft-draft/2",
      stations: [
        { id: "tool_rest", name: "工具休息工位", count: 2, role: "station", devices: ["保护气缸"] },
        { id: "robot", name: "KUKA机器人作业工位", count: 1, role: "robot", devices: ["KUKA机器人"] },
      ],
      flows: [
        {
          id: "flow_1",
          title: "请求取工具",
          steps: [
            { id: "s1", kind: "check", label: "检测是否有工具", condition: "在位=1（否则:空位禁取）", stable_ms: 200, timeout_ms: 3000, on_fail: "alarm" },
            { id: "s2", kind: "actuate", label: "保护气缸伸出", timeout_ms: 5000, on_fail: "alarm" },
            { id: "s3", kind: "robot", label: "机器人移动", timeout_ms: 15000, on_fail: "alarm" },
          ],
        },
      ],
      hints: [
        {
          flow_id: "flow_1",
          insert_after: 1,
          message: "「保护气缸伸出」后紧跟机器人动作，建议插入到位确认",
          suggested_node: { id: "h1", kind: "check", label: "到位确认", condition: "到位=1", stable_ms: 200, timeout_ms: 5000, on_fail: "alarm" },
        },
      ],
      interlocks: [
        { id: "il_pick_place_mutex", label: "取 / 放请求严格互斥", status: "confirmed", category: "mutex" },
      ],
      safety: { fault_reaction: "stop", recovery_mode: "review_reset", estop_readonly: true, debounce_ms: 200, default_timeout_ms: 5000 },
      warnings: ["动作原句引用略有出入，已转为软提示"],
    };

    const html = renderToStaticMarkup(
      <CraftDraftBoard projectId="prj-test" draft={draft} busy={false} onDraftCommitted={vi.fn()} />,
    );

    expect(html).toContain("工具休息工位");
    expect(html).toContain("×2");
    expect(html).toContain("在位=1（否则:空位禁取）");
    expect(html).toContain("一键补插");
    expect(html).toContain("确定白板并直转蓝图画布 →");
    expect(html).toContain("AF-05/16 急停只读");
    expect(html).toContain("软提示");
    expect(html).toContain("撤销");
    expect(html).toContain("在请求取工具开头插入节点");
  });
});
