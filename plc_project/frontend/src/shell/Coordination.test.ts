import { describe, expect, it } from "vitest";
import {
  milestones,
  releaseEvidence,
  type Policy,
  type ControlState,
} from "./Coordination";

const policy: Policy = {
  source: "test",
  timeout_ms: 10,
  controls: [
    {
      index: 1,
      name: "测量",
      members: [
        {
          station: "Post",
          number: 4,
          name: "测头",
          request: 2,
          hold: 3,
          contacts: [
            {
              label: "退出",
              location: "外侧",
              inputs: [],
              expected: false,
              key: "Switch.Active",
            },
          ],
        },
      ],
    },
  ],
};
function frame(
  scan: number,
  inside: boolean,
  locked: boolean,
  signal?: boolean,
) {
  const coordination: ControlState = {
    locked,
    reviewed: false,
    zones: [
      {
        name: "测量",
        ticket: 1,
        requests: [],
        inside: inside ? ["Post"] : [],
        waiting: [],
        release_ok: {},
        pending_ms: 0,
        wait_ms: {},
      },
    ],
    checkpoint: locked
      ? {
          zone: 1,
          station: "Post",
          step: 0,
          task: 3,
          epoch: 1,
          reason: "release_timeout",
        }
      : undefined,
  };
  return {
    scan,
    stations: { Post: { observations: { "Switch.Active": signal } } },
    coordination,
  };
}
describe("共享区诊断", () => {
  it("多步占用回到最后实际步，内外层在同一实例", () => {
    const config = structuredClone(policy);
    const m = config.controls[0].members[0];
    m.path = [3, 5, 7];
    m.children = ["内侧"];
    const frames = [
      frame(21, false, false),
      frame(22, true, false, true),
      frame(23, false, true),
    ];
    Object.assign(frames[0].stations.Post, { step: 7 });
    const state = frames[2].coordination;
    state.zones[0].owner = "Post";
    state.zones.push({ ...state.zones[0], name: "内侧" });
    expect(releaseEvidence(frames, state, config)?.step).toBe(7);
    expect(milestones(frames, config).map((x) => x.label)).toContain(
      "嵌套占用",
    );
    m.children = [];
    expect(milestones(frames, config).map((x) => x.label)).not.toContain(
      "嵌套占用",
    );
  });
  it("复核看首次锁定前的证据，保留实际扫描号", () => {
    const frames = [
      frame(11, false, false),
      frame(12, true, false, true),
      frame(13, false, true, false),
      frame(14, false, true, false),
    ];
    expect(milestones(frames)).toEqual([{ i: 2, label: "首次中止", scan: 13 }]);
    const result = releaseEvidence(frames, frames[3].coordination, policy);
    expect(result?.sample).toBe(12);
    expect(result?.last).toBe(0);
    expect(result?.contacts[0].actual).toBe(1);
  });
  it("缺少反馈不当作零值", () => {
    const frames = [frame(25, false, false), frame(26, false, true)];
    const result = releaseEvidence(frames, frames[1].coordination, policy);
    expect(result?.contacts).toHaveLength(1);
    expect(result?.contacts[0].actual).toBeUndefined();
    expect(result?.last).toBe(-1);
  });
});
