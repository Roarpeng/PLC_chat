import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Background,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  getSmoothStepPath,
  useReactFlow,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import type { BlueprintProject } from "../state/stationWorkspace";
import type { Frame } from "./deviceModel";
import type { ExitEdit } from "./stepEditor";
import {
  buildCellWorkflowModel,
  buildJobSwapEdits,
  pickNextStepNumber,
  type WorkflowJobCard,
} from "./cellWorkflowModel";

type Props = {
  project: BlueprintProject;
  frame?: Frame | null;
  live?: boolean;
  selectedStation?: string;
  busy?: boolean;
  onEnterStation: (station: string, step?: number) => void;
  onSelectStation?: (station: string) => void;
  onInsertStep?: (station: string, afterStep: number, newStepNo: number, title: string) => void;
  onInsertJobPrompt?: (prompt: string) => void;
  onSwapJobs?: (station: string, edits: ExitEdit[], prompt: string) => void;
  onDeleteJob?: (station: string, stepIds: number[], prompt: string) => void;
  onOpenFlowLibrary?: (targetStation?: string) => void;
};

type PillNodeData = {
  title: string;
  subtitle?: string;
  kind: "start" | "end";
};

type JobNodeData = {
  job: WorkflowJobCard;
  selected: boolean;
  liveActive: boolean;
  canMoveLeft: boolean;
  canMoveRight: boolean;
  busy?: boolean;
  onSelect: () => void;
  onEnter: () => void;
  onMoveLeft?: () => void;
  onMoveRight?: () => void;
  onDelete?: () => void;
};

type InsertEdgeData = {
  orchStation?: string;
  afterStep?: number;
  afterLabel: string;
  targetStationHint?: string;
  onOpenInsert: (ctx: {
    orchStation?: string;
    afterStep?: number;
    afterLabel: string;
    targetStationHint?: string;
  }) => void;
};

function WorkflowPillNode({ data }: NodeProps) {
  const { title, subtitle, kind } = data as unknown as PillNodeData;
  return (
    <div className={`wf-node-pill wf-node-pill--${kind}`}>
      {kind === "end" && <Handle id="in" type="target" position={Position.Left} />}
      <strong>{kind === "start" ? "▶ " : "● "}{title}</strong>
      {subtitle && <small>{subtitle}</small>}
      {kind === "start" && <Handle id="next" type="source" position={Position.Right} />}
    </div>
  );
}

function WorkflowJobNode({ data }: NodeProps) {
  const {
    job,
    selected,
    liveActive,
    canMoveLeft,
    canMoveRight,
    busy,
    onSelect,
    onEnter,
    onMoveLeft,
    onMoveRight,
    onDelete,
  } = data as unknown as JobNodeData;

  return (
    <div
      className={[
        "wf-job-node",
        selected ? "is-selected" : "",
        liveActive ? "is-live-active" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      style={{ borderLeftColor: job.targetColor }}
      onClick={(e) => {
        e.stopPropagation();
        onSelect();
      }}
      onDoubleClick={(e) => {
        e.stopPropagation();
        onEnter();
      }}
      title="双击进入工位竖向流程图"
    >
      <Handle id="in" type="target" position={Position.Left} />
      <div className="wf-job-node__top">
        <span
          className="wf-station-tag"
          style={{ color: job.targetColor, borderColor: `${job.targetColor}44`, background: `${job.targetColor}10` }}
        >
          {job.targetStation} · {job.targetStationName}
        </span>
        <span className="wf-step-pill">
          {job.orchestratorStepIds.length > 1
            ? `步 ${job.firstStep}..${job.lastStep}`
            : `步 ${job.firstStep}`}
        </span>
      </div>

      <div className="wf-job-node__body">
        <strong>{job.title}</strong>
        {job.flowBadge && <span className="cv-tpl-chip">{job.flowBadge}</span>}
        <small>{job.subtitle}</small>
      </div>

      <div className="wf-job-node__foot">
        <div className="wf-job-node__move">
          {onMoveLeft && (
            <button
              type="button"
              disabled={busy || !canMoveLeft}
              title="前移工序"
              onClick={(e) => {
                e.stopPropagation();
                onMoveLeft();
              }}
            >
              ←
            </button>
          )}
          {onMoveRight && (
            <button
              type="button"
              disabled={busy || !canMoveRight}
              title="后移工序"
              onClick={(e) => {
                e.stopPropagation();
                onMoveRight();
              }}
            >
              →
            </button>
          )}
          {job.canDelete && onDelete && (
            <button
              type="button"
              className="is-danger"
              disabled={busy}
              title="删除此作业节点"
              onClick={(e) => {
                e.stopPropagation();
                onDelete();
              }}
            >
              删
            </button>
          )}
        </div>
        <button
          type="button"
          className="wf-enter-link"
          onClick={(e) => {
            e.stopPropagation();
            onEnter();
          }}
        >
          流程图 ↗
        </button>
      </div>
      <Handle id="next" type="source" position={Position.Right} />
    </div>
  );
}

function WorkflowInsertEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  markerEnd,
  style,
  data,
}: EdgeProps) {
  const [edgePath, labelX, labelY] = getSmoothStepPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
    borderRadius: 12,
  });
  const edgeData = data as InsertEdgeData | undefined;

  return (
    <>
      <BaseEdge id={id} path={edgePath} markerEnd={markerEnd} style={style} />
      {edgeData && (
        <EdgeLabelRenderer>
          <div
            className="wf-edge-insert-wrap nopan nodrag"
            style={{
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
            }}
          >
            <button
              type="button"
              className="wf-edge-plus"
              title={`在「${edgeData.afterLabel}」之后插入作业`}
              aria-label={`在${edgeData.afterLabel}后插入作业`}
              onClick={(e) => {
                e.stopPropagation();
                edgeData.onOpenInsert({
                  orchStation: edgeData.orchStation,
                  afterStep: edgeData.afterStep,
                  afterLabel: edgeData.afterLabel,
                  targetStationHint: edgeData.targetStationHint,
                });
              }}
            >
              +
            </button>
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const NODE_TYPES = {
  workflowPill: WorkflowPillNode,
  workflowJob: WorkflowJobNode,
};

const EDGE_TYPES = {
  workflowInsert: WorkflowInsertEdge,
};

function CellWorkflowInner(props: Props) {
  const {
    project,
    frame,
    live,
    selectedStation,
    busy,
    onEnterStation,
    onSelectStation,
    onInsertStep,
    onInsertJobPrompt,
    onSwapJobs,
    onDeleteJob,
    onOpenFlowLibrary,
  } = props;

  const reactFlow = useReactFlow();
  const model = useMemo(() => buildCellWorkflowModel(project), [project]);
  const [routeMode, setRouteMode] = useState<string>(() => model.routes[0]?.id || "all");
  const [insertCtx, setInsertCtx] = useState<{
    orchStation?: string;
    afterStep?: number;
    afterLabel: string;
    targetStationHint?: string;
  } | null>(null);
  const [insertTab, setInsertTab] = useState<"service" | "custom" | "template">("service");
  const [pickedStation, setPickedStation] = useState<string>("");
  const [pickedService, setPickedService] = useState<string>("");
  const [customTitle, setCustomTitle] = useState<string>("");

  useEffect(() => {
    if (routeMode !== "all" && !model.routes.some((r) => r.id === routeMode)) {
      setRouteMode(model.routes[0]?.id || "all");
    }
  }, [model.routes, routeMode]);

  const activeRoutes = useMemo(() => {
    if (routeMode === "all") return model.routes;
    const found = model.routes.find((r) => r.id === routeMode);
    return found ? [found] : model.routes.slice(0, 1);
  }, [model.routes, routeMode]);

  const openInsertModal = useCallback(
    (ctx: {
      orchStation?: string;
      afterStep?: number;
      afterLabel: string;
      targetStationHint?: string;
    }) => {
      setInsertCtx(ctx);
      const defaultOpt =
        model.stationOptions.find((o) => o.station === ctx.targetStationHint) ||
        model.stationOptions[0];
      setPickedStation(defaultOpt?.station || "");
      setPickedService(defaultOpt?.services[0]?.title || "");
      setCustomTitle("");
      setInsertTab(defaultOpt ? "service" : "custom");
    },
    [model.stationOptions],
  );

  const { nodes, edges } = useMemo(() => {
    const outNodes: Node[] = [];
    const outEdges: Edge[] = [];
    const X_START = 40;
    const X_GAP = 290;
    const SUB_ROW_GAP = 185;
    const CARDS_PER_ROW = 4;

    let routeStartY = 48;
    activeRoutes.forEach((route) => {
      const startId = `wf-start:${route.id}`;
      outNodes.push({
        id: startId,
        type: "workflowPill",
        position: { x: X_START, y: routeStartY + 26 },
        data: {
          title: model.routes.length > 1 ? route.title : "作业启动",
          subtitle: route.condition || "周期开始",
          kind: "start",
        } satisfies PillNodeData,
      });

      let prevId = startId;
      let prevStep = route.entryStep ?? model.orchestrator?.initial_step;
      let prevLabel = "作业启动";
      let maxSlotY = routeStartY;

      route.jobs.forEach((job, jIdx) => {
        // Slot 0 on Row 0 is Start pill; Job 0..2 take Slots 1..3 on Row 0; Job 3+ wrap cleanly in 4-per-row grid
        const slotIdx = jIdx + 1;
        const row = Math.floor(slotIdx / CARDS_PER_ROW);
        const col = slotIdx % CARDS_PER_ROW;
        const x = X_START + col * X_GAP;
        const y = routeStartY + row * SUB_ROW_GAP;
        if (y > maxSlotY) maxSlotY = y;

        const swapLeft =
          model.orchestrator && onSwapJobs && jIdx > 0
            ? buildJobSwapEdits(model.orchestrator, route.jobs, jIdx - 1, jIdx)
            : null;
        const swapRight =
          model.orchestrator && onSwapJobs && jIdx < route.jobs.length - 1
            ? buildJobSwapEdits(model.orchestrator, route.jobs, jIdx, jIdx + 1)
            : null;
        const liveStep = frame?.stations[job.orchestratorStation || job.targetStation]?.step;
        const liveActive =
          liveStep != null &&
          (job.orchestratorStepIds.includes(liveStep) ||
            (job.targetBranchStep != null && frame?.stations[job.targetStation]?.step === job.targetBranchStep));

        outNodes.push({
          id: job.id,
          type: "workflowJob",
          position: { x, y },
          data: {
            job,
            selected: selectedStation === job.targetStation,
            liveActive,
            canMoveLeft: Boolean(swapLeft),
            canMoveRight: Boolean(swapRight),
            busy,
            onSelect: () => onSelectStation?.(job.targetStation),
            onEnter: () => onEnterStation(job.targetStation, job.targetBranchStep),
            onMoveLeft:
              swapLeft && model.orchestrator && onSwapJobs
                ? () =>
                    onSwapJobs(
                      model.orchestrator!.station,
                      swapLeft,
                      `在作业流转中将「${job.title}」前移`,
                    )
                : undefined,
            onMoveRight:
              swapRight && model.orchestrator && onSwapJobs
                ? () =>
                    onSwapJobs(
                      model.orchestrator!.station,
                      swapRight,
                      `在作业流转中将「${job.title}」后移`,
                    )
                : undefined,
            onDelete:
              job.canDelete && onDeleteJob
                ? () =>
                    onDeleteJob(
                      job.orchestratorStation || job.targetStation,
                      job.orchestratorStepIds,
                      `删除作业节点「${job.title}」（步 ${job.orchestratorStepIds.join(", ")}）`,
                    )
                : undefined,
          } satisfies JobNodeData,
        });

        outEdges.push({
          id: `edge:${prevId}->${job.id}`,
          source: prevId,
          target: job.id,
          sourceHandle: "next",
          targetHandle: "in",
          type: prevStep != null ? "workflowInsert" : "smoothstep",
          markerEnd: { type: MarkerType.ArrowClosed, color: "#475569" },
          style: { stroke: "#64748b", strokeWidth: 2 },
          data:
            prevStep != null
              ? ({
                  orchStation: route.orchestratorStation || model.orchestrator?.station,
                  afterStep: prevStep,
                  afterLabel: prevLabel,
                  targetStationHint: job.targetStation,
                  onOpenInsert: openInsertModal,
                } satisfies InsertEdgeData)
              : undefined,
        });

        prevId = job.id;
        prevStep = job.lastStep;
        prevLabel = job.title;
      });

      const endSlot = route.jobs.length + 1;
      const endRow = Math.floor(endSlot / CARDS_PER_ROW);
      const endCol = endSlot % CARDS_PER_ROW;
      const endY = routeStartY + endRow * SUB_ROW_GAP;
      if (endY > maxSlotY) maxSlotY = endY;
      const endId = `wf-end:${route.id}`;
      outNodes.push({
        id: endId,
        type: "workflowPill",
        position: { x: X_START + endCol * X_GAP + 30, y: endY + 26 },
        data: {
          title: "周期完成",
          subtitle: "返回待命",
          kind: "end",
        } satisfies PillNodeData,
      });

      outEdges.push({
        id: `edge:${prevId}->${endId}`,
        source: prevId,
        target: endId,
        sourceHandle: "next",
        targetHandle: "in",
        type: prevStep != null ? "workflowInsert" : "smoothstep",
        markerEnd: { type: MarkerType.ArrowClosed, color: "#475569" },
        style: { stroke: "#64748b", strokeWidth: 2 },
        data:
          prevStep != null
            ? ({
                orchStation: route.orchestratorStation || model.orchestrator?.station,
                afterStep: prevStep,
                afterLabel: prevLabel,
                onOpenInsert: openInsertModal,
              } satisfies InsertEdgeData)
            : undefined,
      });

      routeStartY = maxSlotY + 230;
    });

    return { nodes: outNodes, edges: outEdges };
  }, [
    activeRoutes,
    busy,
    frame,
    model.orchestrator,
    model.routes.length,
    onDeleteJob,
    onEnterStation,
    onSelectStation,
    onSwapJobs,
    openInsertModal,
    selectedStation,
  ]);

  useEffect(() => {
    const id = requestAnimationFrame(() => {
      void reactFlow.fitView({ padding: 0.16, maxZoom: 1.08 });
    });
    return () => cancelAnimationFrame(id);
  }, [reactFlow, routeMode, nodes.length]);

  const currentStationOption =
    model.stationOptions.find((o) => o.station === pickedStation) || model.stationOptions[0];

  const handleConfirmInsert = () => {
    if (!insertCtx) return;
    if (insertTab === "template") {
      onOpenFlowLibrary?.(pickedStation || insertCtx.targetStationHint);
      setInsertCtx(null);
      return;
    }
    const orch = model.orchestrator;
    if (insertTab === "custom") {
      const title = customTitle.trim();
      if (!title) return;
      if (orch && insertCtx.afterStep != null && onInsertStep) {
        const nextNo = pickNextStepNumber(orch, insertCtx.afterStep);
        onInsertStep(orch.station, insertCtx.afterStep, nextNo, title);
      } else {
        onInsertJobPrompt?.(`在「${insertCtx.afterLabel}」之后新增作业：${title}`);
      }
      setInsertCtx(null);
      return;
    }
    // Existing station service
    const stName = currentStationOption?.name || pickedStation;
    const svcName = pickedService || currentStationOption?.services[0]?.title || "执行动作";
    onInsertJobPrompt?.(
      `在${orch ? ` ${orch.station} ` : ""}「${insertCtx.afterLabel}」（步 ${insertCtx.afterStep ?? 0}）之后插入作业：调用 ${pickedStation}（${stName}）的「${svcName}」并完成握手`,
    );
    setInsertCtx(null);
  };

  return (
    <section className="wf-shell" aria-label="单元作业流转图">
      <div className="wf-bar">
        <div className="wf-routes" role="group" aria-label="工艺路线">
          {model.routes.map((route) => (
            <button
              key={route.id}
              type="button"
              className={routeMode === route.id ? "bp-chip-btn is-active" : "bp-chip-btn"}
              onClick={() => setRouteMode(route.id)}
            >
              {route.title} ({route.jobs.length})
            </button>
          ))}
          {model.routes.length > 1 && (
            <button
              type="button"
              className={routeMode === "all" ? "bp-chip-btn is-active" : "bp-chip-btn"}
              onClick={() => setRouteMode("all")}
            >
              全部路线
            </button>
          )}
        </div>

        <div className="wf-bar__right">
          {live && frame && <span className="da-tag pass">在线监视中 · #{frame.scan + 1}</span>}
          <button
            type="button"
            className="bp-chip-btn"
            onClick={() => void reactFlow.fitView({ padding: 0.16, maxZoom: 1.08 })}
          >
            适配画布
          </button>
          {onOpenFlowLibrary && (
            <button
              type="button"
              className="bp-chip-btn"
              onClick={() => onOpenFlowLibrary(selectedStation)}
            >
              + 植入标准取放
            </button>
          )}
        </div>
      </div>

      <div className="wf-canvas">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          edgeTypes={EDGE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.16, maxZoom: 1.08 }}
          minZoom={0.25}
          maxZoom={1.6}
          onPaneClick={() => setInsertCtx(null)}
        >
          <Background color="#d5dcd0" gap={22} size={1} />
          <Controls showInteractive={false} />
        </ReactFlow>

        {insertCtx && (
          <div className="wf-popover" role="dialog" aria-label="插入作业">
            <div className="wf-popover__head">
              <strong>在「{insertCtx.afterLabel}」之后插入作业</strong>
              <button type="button" onClick={() => setInsertCtx(null)}>
                ×
              </button>
            </div>
            <div className="wf-popover__tabs" role="tablist">
              <button
                type="button"
                className={insertTab === "service" ? "is-active" : ""}
                onClick={() => setInsertTab("service")}
              >
                已有工位动作
              </button>
              <button
                type="button"
                className={insertTab === "template" ? "is-active" : ""}
                onClick={() => setInsertTab("template")}
              >
                标准取放模板
              </button>
              <button
                type="button"
                className={insertTab === "custom" ? "is-active" : ""}
                onClick={() => setInsertTab("custom")}
              >
                自定义作业
              </button>
            </div>

            {insertTab === "service" && (
              <div className="wf-popover__body">
                <label>
                  目标物理工位
                  <select
                    value={pickedStation}
                    onChange={(e) => {
                      const nextSt = e.target.value;
                      setPickedStation(nextSt);
                      const opt = model.stationOptions.find((o) => o.station === nextSt);
                      setPickedService(opt?.services[0]?.title || "");
                    }}
                  >
                    {model.stationOptions.map((opt) => (
                      <option key={opt.station} value={opt.station}>
                        {opt.station} · {opt.name}
                      </option>
                    ))}
                  </select>
                </label>
                {currentStationOption && currentStationOption.services.length > 0 && (
                  <label>
                    工位服务 / 动作分支
                    <select
                      value={pickedService}
                      onChange={(e) => setPickedService(e.target.value)}
                    >
                      {currentStationOption.services.map((svc) => (
                        <option key={svc.entryStep + svc.title} value={svc.title}>
                          {svc.title}
                          {svc.flowBadge ? ` [${svc.flowBadge}]` : ` (${svc.stepCount}步)`}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
            )}

            {insertTab === "template" && (
              <div className="wf-popover__body">
                <p className="bp-muted" style={{ margin: 0, fontSize: 12 }}>
                  直接为工位植入标准 00–70 取料 / 放料安全握手流程模板（自动配对机器人并避免步号冲突）。
                </p>
              </div>
            )}

            {insertTab === "custom" && (
              <div className="wf-popover__body">
                <label>
                  新作业名称
                  <input
                    type="text"
                    value={customTitle}
                    placeholder="例如：吹气清洁 / 视觉复检 / 工具锁定确认"
                    onChange={(e) => setCustomTitle(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleConfirmInsert();
                    }}
                  />
                </label>
              </div>
            )}

            <div className="wf-popover__foot">
              <button type="button" onClick={() => setInsertCtx(null)}>
                取消
              </button>
              <button
                type="button"
                className="bp-primary"
                disabled={busy || (insertTab === "custom" && !customTitle.trim())}
                onClick={handleConfirmInsert}
              >
                {insertTab === "template" ? "打开模板库 →" : "生成变更草案"}
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

export function CellWorkflowCanvas(props: Props) {
  return (
    <ReactFlowProvider>
      <CellWorkflowInner {...props} />
    </ReactFlowProvider>
  );
}
