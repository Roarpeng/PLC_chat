import { afterEach, describe, expect, it, vi } from "vitest";
import {
  blueprintApi,
  firstTraceDifference,
  kukaScans,
  parseGatewayDetail,
  postStation,
  sameFiles,
  type BlueprintProject,
  type ReplayResult,
} from "./stationWorkspace";
import {
  deriveObjectStates,
  detectConflictCollisions,
  expandCollapsedForProposal,
  expandCollapsedForStations,
  focusDiagnosticView,
  type ExtendedBlueprintProposal,
  type ExtendedBlueprintRecord,
} from "../shell/BlueprintWorkspace";
import { mapYamlFileEntries, validateYamlBundle } from "../shell/BlueprintImportModal";
import {
  REPLAY_PRESETS,
  findFirstReplayDivergence,
  formatObservedValue,
} from "../shell/BlueprintReplayPanel";
import { resolveJobHistoryStatus, summarizeIoBinding } from "../shell/BlueprintDeliveryPanel";

describe("station workspace review", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("compares all files independently of object insertion order", () => {
    expect(sameFiles({ a: "one", b: "two" }, { b: "two", a: "one" })).toBe(true);
    expect(sameFiles({ a: "one" }, { a: "changed" })).toBe(false);
    expect(sameFiles({ a: "one" }, { a: "one", b: "two" })).toBe(false);
  });

  it("finds a changed robot command even when the step is unchanged", () => {
    const first = {
      trace: [{ step: 54, actions: [{ call: "Robot.RunJob", args: [5, 17] }] }],
    } as ReplayResult;
    const second = {
      trace: [{ step: 54, actions: [{ call: "Robot.RunJob", args: [5, 0] }] }],
    } as ReplayResult;
    expect(firstTraceDifference(first, second)).toBe(0);
    expect(firstTraceDifference(first, first)).toBe(-1);
  });

  it("provides a four-scan battery completion pulse followed by a stable feedback", () => {
    const scans = kukaScans(true) as { status: Record<string, unknown> }[];
    expect(scans.slice(40, 44).every((scan) => scan.status["IO.BattSt_SwapDone"] === true)).toBe(
      true,
    );
    expect(scans[44].status["IO.BattSt_SwapDone"]).toBe(false);
    expect(scans[60].status["IO.BattSt_SwapDone"]).toBe(true);
    expect(scans[20].status["Batt.LowPulse"]).toBe(true);
  });

  it("unwraps { ok, data } envelope from blueprintApi and postStation", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/projects/prj-1/conversations") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ ok: true, data: { id: "cv-1", title: "换电", scope: "ST60" } }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(
        JSON.stringify({ ok: true, data: { spec_hash: "abc123" } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const chat = await blueprintApi<{ id: string; scope: string }>(
      "prj-1",
      "/conversations",
      "POST",
      { title: "换电", scope: "ST60" },
    );
    expect(chat).toEqual({ id: "cv-1", title: "换电", scope: "ST60" });

    const preview = await postStation<{ spec_hash: string }>("/preview", { files: {} });
    expect(preview.spec_hash).toBe("abc123");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("preserves HTTP 409 conflict payload on GatewayError", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          detail: {
            state: "conflict",
            base_hash: "aaaa1111",
            current_hash: "bbbb2222",
            current_diff: "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n",
            proposal_id: "prop-1",
          },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      blueprintApi("prj-1", "/proposals/cv-1/prop-1/apply", "POST", {}),
    ).rejects.toMatchObject({
      name: "GatewayError",
      status: 409,
    });
  });

  it("parses structured GatewayError diagnostics via parseGatewayDetail", () => {
    const parsed = parseGatewayDetail({
      status: 422,
      body: {
        detail: {
          message: "悬空引用",
          diagnostics: [{ message: "端口未连接", station: "ST02", step: 20, port: "ReadyIn" }],
        },
      },
    });
    expect(parsed.message).toBe("悬空引用");
    expect(parsed.diagnostics).toEqual([
      { message: "端口未连接", station: "ST02", step: 20, port: "ReadyIn" },
    ]);
  });

  it("verifies workspace import validation, object states, selective expansion, conflict detection, replay & delivery helpers", () => {
    const yamlFiles = mapYamlFileEntries([
      { name: "cell.yaml", text: "schema: cell/1" },
      { name: "af-driver-registry.yaml", text: "drivers: {}" },
      { name: "ST60.yaml", text: "station: ST60" },
    ]);
    expect(validateYamlBundle(yamlFiles).ready).toBe(true);

    const project: BlueprintProject = {
      name: "Cell",
      title: "Cell",
      profile: {},
      signal_count: 1,
      signals: { SwapDone: { dir: "in", type: "Bool", label: "换电完成", station: 99 } },
      stations: [
        {
          station: "ST01",
          number: 1,
          name: "上料站",
          file: "stations/ST01.yaml",
          region: "上料区",
          ports: { Ready: { direction: "out", type: "Bool", label: "就绪" } },
          sequences: {},
          steps: [],
        },
        {
          station: "ST02",
          number: 2,
          name: "加工站",
          file: "stations/ST02.yaml",
          region: "加工区",
          ports: { ReadyIn: { direction: "in", type: "Bool", label: "就绪" } },
          sequences: {},
          steps: [],
        },
        {
          station: "ST60",
          number: 60,
          name: "搬运站",
          file: "stations/ST60.yaml",
          region: "搬运区",
          ports: {},
          sequences: { 换电子流程: 60 },
          steps: [],
        },
      ],
    };

    const record: ExtendedBlueprintRecord = {
      project_id: "prj-1",
      name: "TIA + AF",
      source: "tia",
      imported_objects: ["ST01", "FB_Pending"],
      pending_relations: ["FB_Pending 待确认"],
      files: {},
      spec_hash: "h1",
      source_sha256: "s1",
      project,
      view: { level: "project" },
    };
    const objStates = deriveObjectStates(record);
    expect(objStates.restored.map((o) => o.name)).toEqual(["ST01"]);
    expect(objStates.pending.map((o) => o.name)).toEqual(["FB_Pending"]);

    expect(
      expandCollapsedForStations(["上料区", "加工区", "搬运区"], project.stations, new Set(["ST01"])),
    ).toEqual(["加工区", "搬运区"]);

    const proposal = {
      proposal_id: "p1",
      project_id: "prj-1",
      conversation_id: "c1",
      base_hash: "h1",
      candidate_hash: "h2",
      operation: { kind: "step", station: "ST60", step: 61 },
      files: { "stations/ST60.yaml": "new" },
      diff: "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n",
      state: "draft",
      preview: {} as ExtendedBlueprintProposal["preview"],
    } as ExtendedBlueprintProposal;
    expect(
      expandCollapsedForProposal(
        { collapsed: ["上料区", "搬运区", "ST60:换电子流程"] },
        project,
        proposal,
        { "stations/ST60.yaml": "old" },
      ),
    ).toEqual(["上料区"]);

    const diagView = focusDiagnosticView(
      { level: "project", collapsed: ["上料区", "加工区"] },
      project,
      { station: "ST02", step: 10 },
    );
    expect(diagView.level).toBe("station");
    expect(diagView.collapsed).toEqual(["上料区"]);

    expect(
      detectConflictCollisions(
        "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n",
        "--- a/stations/ST60.yaml\n+++ b/stations/ST60.yaml\n",
      ).length,
    ).toBeGreaterThan(0);

    expect(REPLAY_PRESETS.length).toBeGreaterThanOrEqual(4);
    expect(formatObservedValue(null)).toBe("未知");
    expect(
      findFirstReplayDivergence(
        [{ stations: { ST60: { step: 53 } } }],
        [{ stations: { ST60: { step: 54 } } }],
      ),
    ).toBe(0);

    expect(resolveJobHistoryStatus({ job_id: "j1", spec_hash: "h0", state: "done" }, "h1")).toBe(
      true,
    );
    expect(summarizeIoBinding(record, [])).toContain("FB_Pending 待确认");
  });
});
