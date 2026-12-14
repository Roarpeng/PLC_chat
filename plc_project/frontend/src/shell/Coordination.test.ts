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
