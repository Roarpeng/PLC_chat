/** 工程容器前端 API 层：项目蓝图工作台导入 TIA 导出件时用它建工程（wire snake_case → camelCase）。 */
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/plcGateway", () => ({
  requestPlc: vi.fn(),
}));

import { requestPlc } from "../lib/plcGateway";
import { createProject } from "./projects";

const mockedRequest = vi.mocked(requestPlc);

beforeEach(() => {
  mockedRequest.mockReset();
});

describe("createProject", () => {
  it("POST /canvas/projects {project_name, canvas?}，秒级时间戳归一为毫秒", async () => {
    mockedRequest.mockResolvedValueOnce({
      id: "prj-new",
      project_name: "夹紧工站",
      canvas: { project_name: "夹紧工站", blocks: {}, hmi_widgets: {}, tags: {} },
      created_at: 1790000000,
      updated_at: 1790000000,
      conversation_count: 2,
    } as never);
    const canvas = { project_name: "夹紧工站", blocks: {}, hmi_widgets: {}, tags: {} };
    const project = await createProject("夹紧工站", canvas);
    const [url, init] = mockedRequest.mock.calls[0];
    expect(url).toBe("/api/v1/plc/canvas/projects");
    expect((init as RequestInit).method).toBe("POST");
    expect(JSON.parse((init as RequestInit).body as string)).toEqual({ project_name: "夹紧工站", canvas });
    expect(project).toEqual({
      id: "prj-new",
      name: "夹紧工站",
      createdAt: 1790000000 * 1000,
      updatedAt: 1790000000 * 1000,
      conversationCount: 2,
      canvas,
    });
  });

  it("不带画布时 body 只有 project_name；没有 id 的应答 → null", async () => {
    mockedRequest.mockResolvedValueOnce({ project_name: "无 id" } as never);
    expect(await createProject("夹紧工站")).toBeNull();
    expect(JSON.parse((mockedRequest.mock.calls[0][1] as RequestInit).body as string)).toEqual({ project_name: "夹紧工站" });
  });

  it("网关不可达时静默降级为 null，不抛错", async () => {
    mockedRequest.mockRejectedValue(new Error("gateway down") as never);
    await expect(createProject("X")).resolves.toBeNull();
  });
});
