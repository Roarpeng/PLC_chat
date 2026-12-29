import { afterEach, describe, expect, it, vi } from "vitest";
import {
  bindingExportDownloadUrl,
  blueprintApi,
  deleteBinding,
  deleteDocument,
  exportForBinding,
  listBindings,
  listDocuments,
  saveBinding,
  uploadDocument,
  describeAutoBinding,
  documentParseSummary,
  kukaScans,
  orderEntriesForPicking,
  parseGatewayDetail,
  type BlueprintProject,
} from "./stationWorkspace";
import { TIA_MAX_FILES, TIA_MAX_FILE_CHARS, parseTiaXmlFiles } from "./tiaXmlImport";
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

  it("handles a single upload receipt followed by list and remove on a blank project", async () => {
    const file = new File(["test"], "PLC_IO.pdf", { type: "application/pdf" });
    const doc = {
      doc_id: "doc_123", filename: file.name, doc_kind: "tia_pdf", size_bytes: file.size,
      stats: { io_count: 113, db_count: 0, host_comm_count: 0 }, warnings: [],
    };
    const facts = { io_entries: [], host_comm: [], db_blocks: [], collisions: [] };
    const response = (data: unknown) => new Response(JSON.stringify({ ok: true, data }));
    const mock = vi.fn()
      .mockResolvedValueOnce(response({ document: doc, facts, auto_binding: { applied: [], skipped: "no_spec" } }))
      .mockResolvedValueOnce(response({ documents: [doc], facts }))
      .mockResolvedValueOnce(response({ deleted: doc.doc_id, documents: [], facts }));
    vi.stubGlobal("fetch", mock);
    const uploaded = await uploadDocument("test", file);
    expect(uploaded.document.stats.io_count).toBe(113);
    expect(mock.mock.calls[0][1].body.get("file").name).toBe(file.name);
    const listed = await listDocuments("test");
    expect(listed.documents).toEqual([uploaded.document]);
    expect((await deleteDocument("test", listed.documents[0].doc_id)).documents).toEqual([]);
    expect(mock.mock.calls[2][0]).toMatch(/documents\/doc_123$/);
    expect(mock.mock.calls[2][1].method).toBe("DELETE");
  });

  it("rejects malformed document responses before updating the view", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"ok":true,"data":{"document":{},"facts":{}}}')));
    await expect(uploadDocument("test", new File(["test"], "bad.pdf"))).rejects.toThrow("上传回执不完整");
    await expect(listDocuments("test")).rejects.toThrow("资料清单不完整");
    await expect(deleteDocument("test", "doc_1")).rejects.toThrow("资料清单不完整");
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

  it("unwraps { ok, data } envelope from blueprintApi", async () => {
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

    const workspace = await blueprintApi<{ spec_hash: string }>("prj-1");
    expect(workspace.spec_hash).toBe("abc123");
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

  it("summarizes a parsed document as IO variables plus the non-IO variables that were not adopted", () => {
    // 产品决策：IO 表只采用物理 IO（%I/%Q），中间变量只报数，不阻断流程。
    expect(documentParseSummary({ io_count: 113, non_io_count: 21, db_count: 0, host_comm_count: 0 })).toBe(
      "IO 变量 113 个，非 IO 变量 21 个（未采用）",
    );
    // 这个字段之前的资料没有：没有非 IO 变量时不多说一句。
    expect(documentParseSummary({ io_count: 113, db_count: 0, host_comm_count: 0 })).toBe("IO 变量 113 个");
    expect(documentParseSummary({ io_count: 0, db_count: 1, host_comm_count: 20 })).toBe(
      "IO 变量 0 个，上位机字段 20 个，DB 契约 1 个",
    );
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

describe("IO picking order and auto-binding summary", () => {
  const entry = (id: string, name: string, logical_address: string, dir: "I" | "Q") => ({
    id,
    name,
    data_type: "Bool",
    logical_address,
    dir,
    byte: 0,
    bit: 0,
    width: "X",
    comment: "",
    source_file: "io.xlsx",
  });
  const rows = [
    { signal: "SigA", address: "%I0.0" },
    { signal: "SigB", address: " %q0.1 " },
    { signal: "SigC", address: "" },
    { signal: "SigD", address: "%I0.0" },
  ];

  it("puts unbound entries first and already-bound ones last, naming who holds them", () => {
    const entries = [entry("e1", "A", "%I0.0", "I"), entry("e2", "B", "%Q0.1", "Q"), entry("e3", "C", "%I0.1", "I")];
    expect(orderEntriesForPicking(entries, rows, "SigC")).toEqual({
      free: [entries[2]],
      taken: [
        { entry: entries[0], owner: "SigA、SigD" },
        { entry: entries[1], owner: "SigB" },
      ],
    });
  });

  it("keeps the signal's own address among the free ones so the dropdown does not jump away", () => {
    const entries = [entry("e1", "A", "%I0.0", "I"), entry("e3", "C", "%I0.1", "I")];
    // 只有 SigA 自己占着 %I0.0：对它来说这个点位没被别人占用
    expect(orderEntriesForPicking(entries, [rows[0]], "SigA")).toEqual({
      free: [entries[0], entries[1]],
      taken: [],
    });
    // 但同一个地址还有别的信号占着（冲突）：仍然算已占用，并指出是谁
    expect(orderEntriesForPicking(entries, rows, "SigA").taken).toEqual([
      { entry: entries[0], owner: "SigD" },
    ]);
  });

  it("describes only what the auto binding actually did", () => {
    expect(describeAutoBinding(null)).toBe("");
    expect(describeAutoBinding(undefined)).toBe("");
    expect(describeAutoBinding({ applied: [], skipped: "no_match", spec_hash: "h1" })).toBe("");
    expect(
      describeAutoBinding({ applied: [], skipped: "", spec_hash: "h1", error: "规格预检失败" }),
    ).toBe("自动绑定没有完成：规格预检失败");
    const rule = { signal: "A", address: "%I0.0", method: "rule" as const, tag_name: "A" };
    const ai = { signal: "B", address: "%Q0.1", method: "ai" as const, tag_name: "B" };
    expect(describeAutoBinding({ applied: [rule], skipped: "", spec_hash: "h2" })).toBe(
      "已自动绑定 1 个（符号名匹配 1 个）",
    );
    expect(describeAutoBinding({ applied: [ai, rule, rule], skipped: "", spec_hash: "h3" })).toBe(
      "已自动绑定 3 个（符号名匹配 2 个、AI 语义 1 个）",
    );
  });

  it("always sends HTTP method in blueprintApi even when body is undefined and encodes projectId", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
      new Response(JSON.stringify({ ok: true, data: { deleted: "cv-1" } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await blueprintApi("prj/a b", "/conversations/cv-1", "DELETE");
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("/projects/prj%2Fa%20b/conversations/cv-1");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("DELETE");
    expect(fetchMock.mock.calls[0]?.[1]?.body).toBeUndefined();
  });

  it("exposes 1xN bindings API helpers with encoded IDs", async () => {
    const fetchMock = vi
      .fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ ok: true, data: {} }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, data: { bindings: [] } }), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true, data: { binding: { binding_id: "b1", target: "codesys", controller_model_id: "codesys_v35_generic" }, fit: null } }), { status: 200 }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, data: { files: ["project.xml"] } }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, data: { deleted: "b1" } }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);

    await listBindings("p 1");
    await saveBinding("p 1", "b/1", { target: "codesys", controller_model_id: "codesys_v35_generic" });
    await exportForBinding("p 1", "b/1");
    await deleteBinding("p 1", "b/1");

    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("/projects/p%201/bindings");
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain("/projects/p%201/bindings/b%2F1");
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe("PUT");
    expect(String(fetchMock.mock.calls[2]?.[0])).toContain("/projects/p%201/export?binding_id=b%2F1");
    expect(fetchMock.mock.calls[3]?.[1]?.method).toBe("DELETE");
    expect(bindingExportDownloadUrl("p 1", "b/1")).toContain("/projects/p%201/export/download?binding_id=b%2F1");
  });

  it("enforces file count and file size caps in parseTiaXmlFiles", async () => {
    const oversized = { name: "huge.xml", text: "x".repeat(TIA_MAX_FILE_CHARS + 1) };
    const many = Array.from({ length: TIA_MAX_FILES + 2 }, (_, i) => ({ name: `f${i}.xml`, text: "<Doc/>" }));

    const resSize = await parseTiaXmlFiles([oversized], "CapTest");
    expect(resSize.errors[0].message).toContain("单文件体积超过上限");

    const resCount = await parseTiaXmlFiles(many, "CapTest");
    expect(resCount.errors.some((e) => e.message.includes("文件数量超过上限"))).toBe(true);
  });
});
