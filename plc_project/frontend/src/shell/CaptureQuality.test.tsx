import { renderToStaticMarkup } from "react-dom/server";
import { it, expect } from "vitest";
import { CaptureQuality } from "./CaptureQuality";
import { read, traceKeys, type Frame } from "./deviceModel";
import type { ConditionTree } from "../state/stationWorkspace";

it("preserves unknowns under negation, only short-circuits conclusive AND and OR", () => {
  const ref: ConditionTree = ["ref", "Sensor", null, "Active"];
  expect(read(["un", "NOT", ref], {})).toBeNull();
  expect(read(["bin", "AND", ref, ["lit", "FALSE"]], {})).toBe(false);
  expect(read(["bin", "OR", ref, ["lit", "TRUE"]], {})).toBe(true);
});
it("keeps completely absent signals and intermittent gaps on the timeline",()=>{
 const frames=[{stations:{Meter:{capture:{channels:["Flow","Pressure"]},observations:{"IO.Flow":0,"Extra.Value":true}}}},{stations:{Meter:{observations:{}}}}] as unknown as Frame[];
 expect(traceKeys(frames,"Meter")).toEqual(["IO.Flow","IO.Pressure","Extra.Value"])
 expect(traceKeys(frames,"Other")).toEqual([])
});
it("a completed window with a missing sample does not mark the result valid", () => {
  const frame = {
    scan: 18,
    stations: {
      Measuring: {
        capture: {
          step: 30,
          complete: true,
          valid: false,
          count: 4,
          first_issue: { Temperature: 12 },
          unbound: ["Temperature"],
        },
      },
    },
  } as unknown as Frame;
  const view = renderToStaticMarkup(<CaptureQuality frame={frame} />);
  expect(view).toContain("采集窗口已结束");
  expect(view).toContain("数据无效");
  expect(view).toContain("首次异常 #12");
  expect(view).not.toContain("模拟数据齐全");
});
