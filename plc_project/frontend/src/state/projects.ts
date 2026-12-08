/**
 * 工程容器（Project = 唯一权威画布）的前端 API 层。
 *
 * 项目蓝图工作台只在「导入 TIA 导出件」时用到它：先把解析出的画布存成一个工程，
 * 再挂到蓝图项目上。服务端 wire 格式为 snake_case(id/name/updated_at/…)，
 * 本层做 snake→camel 映射，对前端暴露 camelCase。
 *
 * mock-first：走 requestPlc；404 / 网络错 → null，不抛错。
 */
import type { CanvasStateData } from "../canvas/types";
import { requestPlc } from "../lib/plcGateway";

/** 工程 meta(列表口径,不含画布) */
export interface ProjectMeta {
  /** "prj-<hex12>" */
  id: string;
  name: string;
  createdAt?: number;
  updatedAt: number;
  /** 该工程下对话数(服务端 meta.conversation_count) */
  conversationCount?: number;
}

/** 完整工程(含唯一权威画布) */
export interface Project extends ProjectMeta {
  canvas: CanvasStateData;
}

/* ---------------- snake_case wire ↔ camelCase 类型 ---------------- */

type Wire = Record<string, unknown>;

function str(v: unknown): string {
  return typeof v === "string" ? v : "";
}

function num(v: unknown): number {
  return typeof v === "number" && Number.isFinite(v) ? v : 0;
}

/** 时间戳归一:服务端时间单位混杂(POST 新建的 meta 是 epoch 秒),前端一律用毫秒——<1e12 视为秒 ×1000。 */
function tsMs(v: unknown): number {
  const n = num(v);
  return n > 0 && n < 1e12 ? n * 1000 : n;
}

function toProjectMeta(raw: Wire): ProjectMeta {
  return {
    id: str(raw.id),
    name: str(raw.name ?? raw.project_name),
    createdAt: tsMs(raw.created_at ?? raw.createdAt),
    updatedAt: tsMs(raw.updated_at ?? raw.updatedAt),
    conversationCount: num(raw.conversation_count ?? raw.conversationCount),
  };
}

function toProject(raw: Wire): Project | null {
  if (!str(raw.id)) return null;
  return {
    ...toProjectMeta(raw),
    canvas: (raw.canvas ?? {}) as CanvasStateData,
  };
}

/** 新建工程;未传 canvas 则服务端建空白画布。失败 → null */
export async function createProject(
  name: string,
  canvas?: CanvasStateData,
): Promise<Project | null> {
  try {
    return toProject((await requestPlc<Wire>("/api/v1/plc/canvas/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ project_name: name, ...(canvas ? { canvas } : {}) }),
    })) as Wire);
  } catch {
    return null;
  }
}
