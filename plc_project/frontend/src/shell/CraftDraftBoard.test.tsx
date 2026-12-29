import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { cloneFlows, CraftDraftBoard, createDraftPatchQueue, nextStationId } from "./CraftDraftBoard";
import { BlueprintStepIntake } from "./BlueprintStepIntake";
import type { CraftDraft, CraftDraftFlow } from "../state/stationWorkspace";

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

  it("generates non-duplicate station IDs using maxId + 1 instead of length + 1", () => {
    expect(nextStationId([])).toBe("ST01");
    expect(nextStationId([{ id: "ST01" }, { id: "ST03" }])).toBe("ST04");
    expect(nextStationId([{ id: "tool_rest" }, { id: "ST02" }])).toBe("ST03");
  });

  it("never drops rapid keystrokes while a PATCH is in flight and keeps clean deep-cloned undo snapshots", async () => {
    const sent: Record<string, unknown>[] = [];
    let releaseFirst!: () => void;
    const firstInFlight = new Promise<void>((resolve) => {
      releaseFirst = resolve;
    });
    const sendPatch = vi.fn(async (patch: Record<string, unknown>) => {
      sent.push(patch);
      if (sent.length === 1) await firstInFlight;
    });

    const queue = createDraftPatchQueue(sendPatch);
    queue.enqueue({ flows: [{ id: "f1", title: "A", steps: [] }] }, 0);
    // 正在保存期间连续输入，绝不能因为 saving===true 丢弃后续改动
    queue.enqueue({ flows: [{ id: "f1", title: "AB", steps: [] }] }, 0);
    queue.enqueue({ flows: [{ id: "f1", title: "ABC", steps: [] }] }, 0);

    expect(queue.hasPending()).toBe(true);
    releaseFirst();
    await queue.flush();

    expect(sent).toHaveLength(2);
    expect((sent[1].flows as CraftDraftFlow[])[0].title).toBe("ABC");

    // 撤销栈快照深拷贝：改原数组不会污染快照
    const flows: CraftDraftFlow[] = [
      { id: "f1", title: "Flow", steps: [{ id: "s1", kind: "check", label: "初始" }] },
    ];
    const snap = cloneFlows(flows);
    flows[0].steps[0].label = "已修改";
    expect(snap[0].steps[0].label).toBe("初始");
  });

  it("separates hasUnsent from inFlight so server-computed parse_flow_text syncs and debounced edits flush cleanly", async () => {
    let sawUnsentInsideSend = true;
    const sent: Record<string, unknown>[] = [];
    const queue = createDraftPatchQueue(async (patch) => {
      sawUnsentInsideSend = queue.hasUnsent();
      sent.push(patch);
    });

    queue.enqueue({ parse_flow_text: "A -> B" }, 0);
    await queue.flush();
    expect(sent).toEqual([{ parse_flow_text: "A -> B" }]);
    // 发送最后一批时 hasUnsent() 为 false，服务端返回的新 craft_draft 才不会被错误拦截
    expect(sawUnsentInsideSend).toBe(false);

    // 防抖中的待发改动调用 flush() 时应立即发出，不被 cancel() 清空
    queue.enqueue({ flows: [{ id: "f1", title: "Debounced", steps: [] }] }, 300);
    expect(queue.hasUnsent()).toBe(true);
    await queue.flush();
    expect(queue.hasUnsent()).toBe(false);
    expect(sent).toHaveLength(2);
    expect((sent[1].flows as CraftDraftFlow[])[0].title).toBe("Debounced");
  });

  it("renders inline errors passed to BlueprintStepIntake cleanly", () => {
    const html = renderToStaticMarkup(
      <BlueprintStepIntake
        prompt=""
        onPromptChange={vi.fn()}
        answers={{}}
        onSelectAnswer={vi.fn()}
        analysis={null}
        documents={[]}
        facts={null}
        busy={false}
        hasBlueprint={false}
        onAnalyze={vi.fn(async () => {})}
        onGenerate={vi.fn(async () => {})}
        onUploadDocument={vi.fn(async () => {})}
        onDeleteDocument={vi.fn(async () => {})}
        onGoStep={vi.fn()}
        error="白板保存失败：网络超时"
        onError={vi.fn()}
      />,
    );
    expect(html).toContain('role="alert"');
    expect(html).toContain("白板保存失败：网络超时");
  });
});
