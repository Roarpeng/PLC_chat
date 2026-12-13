import { describe, expect, it } from "vitest";
import { explainStations, intakeNames, intakeText, stationLookup } from "./stationLabels";

const examples = [
  { id: "ST01", name: "工具休息位1" },
  { id: "ST02", name: "工具休息位2" },
  { id: "ST03", name: "机器人作业工位" },
];
const names = intakeNames(null, { spec: {
  structure: "process", process: { name: "单元调度" },
  stations: [{ id: "T01", instances: examples.slice(0, 2) }, examples[2]],
}});

describe("station names in operator-facing text", () => {
  it("reads both instances and individual stations from the current interview", () => {
    expect(intakeText("ST00调度节点协调ST01/ST02工具休息位与ST03机器人作业工位", names))
      .toBe("单元调度节点协调工具休息位1、工具休息位2与机器人作业工位");
    expect(intakeText("[已选澄清项] gap_2=ST03为机器人作业工位", names))
      .toBe("已选择 · 机器人作业工位");
    expect(intakeText("ST00与ST03如何交接？", names)).toBe("单元调度与机器人作业工位如何交接？");
  });

  it("keeps technical identifiers and unknown references traceable", () => {
    expect(explainStations("ST03-RB01 ST03.Robot ST03_Cmd TestST03 ST030", names))
      .toBe("ST03-RB01 ST03.Robot ST03_Cmd TestST03 工位 30（ST030）");
    expect(intakeText("无剩余L1阻塞缺口", names)).toBe("关键条件已确认");
    expect(intakeText("fault_reaction=abort", names)).toBe("故障时中止");
  });

  it("does not assign roles from numbering or borrow names across projects", () => {
    const other = intakeNames(null, { spec: { structure: "line", stations: [
      {id:"ST00", name:"进料"}, {id:"ST03", name:"压装"}, {id:"ST04", name:"压装"}
    ] } });
    expect(explainStations("ST00与ST03", other)).toBe("进料与压装（ST03）");
    expect(stationLookup([{station:"ST03",name:"拧紧"}])("ST03")).toBe("拧紧（ST03）");
    expect(explainStations("ST03", names)).toBe("机器人作业工位");
  });
});
