import { useMemo, useState } from "react";
import type { BlueprintProject } from "../state/stationWorkspace";
import {
  buildCellProcessModel,
  type CellProcessBlock,
  type CellProcessStage,
} from "./cellTimelineModel";
import type { Frame } from "./deviceModel";

type Props = {
  project: BlueprintProject;
  frame?: Frame;
  live?: boolean;
  selectedStation?: string;
  onSelectStation?: (station: string) => void;
  onEnterStation: (station: string, step?: number) => void;
  onOpenTiming: (focusStation?: string) => void;
  onOpenFlowLibrary?: () => void;
};

export function CellProcessView({
  project,
  frame,
  live,
  selectedStation,
  onSelectStation,
  onEnterStation,
  onOpenTiming,
  onOpenFlowLibrary,
}: Props) {
  const model = useMemo(() => buildCellProcessModel(project), [project]);
  const [selectedBlockId, setSelectedBlockId] = useState<string>("");

  const allBlocks = useMemo(
    () => model.stages.flatMap((s) => s.blocks),
    [model.stages],
  );
  const selectedBlock: CellProcessBlock | undefined =
    allBlocks.find((b) => b.id === selectedBlockId) ||
    (selectedStation ? allBlocks.find((b) => b.station === selectedStation) : undefined) ||
    allBlocks[0];
  const selectedStage: CellProcessStage | undefined = selectedBlock
    ? model.stages.find((s) => s.index === selectedBlock.stageIndex)
    : undefined;

  const colCount = Math.max(1, model.stages.length);

  return (
    <section className="cv-shell" aria-label="单元项目工艺视图">
      <header className="cv-header">
        <div className="cv-kpis">
          <span className="cv-kpi">
            工位泳道 <strong>{model.lanes.length}</strong>
          </span>
          <span className="cv-kpi">
            工艺阶段 <strong>{model.stages.length}</strong>
          </span>
          <span className="cv-kpi">
            标准流程节点 <strong>{model.totalFlowNodes}</strong>
          </span>
          <span className="cv-kpi">
            并行协同段 <strong>{model.parallelStageCount}</strong>
          </span>
          {frame && (
            <span className="cv-kpi">
              {live ? "在线状态" : "回放"} <strong>#{frame.scan + 1}</strong>
            </span>
          )}
        </div>
        <div className="cv-actions">
          <div className="cv-legend">
            <span><i className="cv-dot cv-dot--orch" />调度主干</span>
            <span><i className="cv-dot cv-dot--action" />取料/动作</span>
            <span><i className="cv-dot cv-dot--interlock" />放料/锁紧</span>
          </div>
          {onOpenFlowLibrary && (
            <button type="button" className="bp-chip-btn" onClick={onOpenFlowLibrary}>
              + 流程节点库
            </button>
          )}
          <button
            type="button"
            className="bp-chip-btn"
            onClick={() => onOpenTiming(selectedBlock?.station)}
          >
            查看单元时序 →
          </button>
        </div>
      </header>

      {!model.lanes.length ? (
        <div className="bp-empty">当前单元尚未生成工站，无法绘制工艺泳道。</div>
      ) : (
        <div className="cv-scroll">
          <div
            className="cv-swim-grid"
            style={{ gridTemplateColumns: `196px repeat(${colCount}, minmax(224px, 1fr))` }}
          >
            <div className="cv-swim-corner">
              <span>工位泳道 / 工序阶段</span>
              <span>{colCount} 段</span>
            </div>
            {model.stages.map((stage) => (
              <div key={stage.index} className="cv-swim-stage-head">
                <div className="cv-swim-stage-head__top">
                  <span className="cv-stage-idx">STAGE {String(stage.index + 1).padStart(2, "0")}</span>
                  {stage.parallel && <span className="cv-parallel-pill">并行协同</span>}
                </div>
                <strong title={stage.title}>{stage.title}</strong>
                {stage.handshakes.length > 0 && (
                  <div className="cv-hs-row">
                    {stage.handshakes.slice(0, 3).map((hs) => (
                      <span
                        key={hs.linkId + hs.fromPort}
                        className={hs.role === "ack" ? "cv-hs-chip is-ack" : "cv-hs-chip"}
                        title={`${hs.fromStation}.${hs.fromPort} → ${hs.toStation}.${hs.toPort}`}
                      >
                        {hs.fromStation}.{hs.fromPort} → {hs.toStation}
                      </span>
                    ))}
                    {stage.handshakes.length > 3 && (
                      <span className="cv-hs-chip">+{stage.handshakes.length - 3}</span>
                    )}
                  </div>
                )}
              </div>
            ))}

            {model.lanes.map((lane, laneIdx) => {
              const liveStep = frame?.stations[lane.station]?.step;
              return (
                <div key={lane.station} style={{ display: "contents" }}>
                  <button
                    type="button"
                    className={
                      selectedStation === lane.station || selectedBlock?.station === lane.station
                        ? "cv-lane-head is-selected"
                        : "cv-lane-head"
                    }
                    onClick={() => onSelectStation?.(lane.station)}
                    onDoubleClick={() => onEnterStation(lane.station)}
                    title="单击选中工位，双击进入工位逻辑"
                  >
                    <div className="cv-lane-head__title">
                      <span>{lane.name}</span>
                      <span className={lane.role === "process" ? "cv-lane-role is-process" : "cv-lane-role"}>
                        {lane.role === "process" ? "调度" : lane.station}
                      </span>
                    </div>
                    {lane.instanceLabel && <small className="bp-dim">{lane.instanceLabel}</small>}
                    {lane.flowBadges.length > 0 && (
                      <div className="cv-lane-badges">
                        {lane.flowBadges.map((fb) => (
                          <span
                            key={fb.id}
                            className={fb.detached ? "cv-tpl-chip is-detached" : "cv-tpl-chip"}
                            title={fb.label}
                          >
                            {fb.badge}
                          </span>
                        ))}
                      </div>
                    )}
                  </button>

                  {model.stages.map((stage) => {
                    const cellBlocks = stage.blocks.filter((b) => b.station === lane.station);
                    return (
                      <div
                        key={`${lane.station}-${stage.index}`}
                        className={laneIdx % 2 === 1 ? "cv-swim-cell cv-swim-cell--lane-alt" : "cv-swim-cell"}
                      >
                        {!cellBlocks.length ? (
                          <div className="cv-cell-pass" title="本阶段该工位保持当前状态" />
                        ) : (
                          cellBlocks.map((block) => {
                            const isSelected = selectedBlock?.id === block.id;
                            const isLiveActive = liveStep != null && liveStep === block.step;
                            const kindClass =
                              block.kind === "orchestrator"
                                ? "is-orchestrator"
                                : block.kind === "pick"
                                  ? "is-pick"
                                  : block.kind === "place"
                                    ? "is-place"
                                    : "";
                            return (
                              <button
                                key={block.id}
                                type="button"
                                className={[
                                  "cv-proc-card",
                                  kindClass,
                                  isSelected ? "is-selected" : "",
                                  isLiveActive ? "is-active" : "",
                                ]
                                  .filter(Boolean)
                                  .join(" ")}
                                onClick={() => {
                                  setSelectedBlockId(block.id);
                                  onSelectStation?.(block.station);
                                }}
                                onDoubleClick={() => onEnterStation(block.station, block.step)}
                              >
                                <div className="cv-proc-card__head">
                                  <strong>{block.title}</strong>
                                  <span className="cv-step-tag">步 {block.step}</span>
                                </div>
                                <div className="cv-proc-card__summary">{block.summary}</div>
                                <div className="cv-proc-card__meta">
                                  <span>{block.durationMs} ms</span>
                                  {block.flowBadge ? (
                                    <span className="cv-tpl-chip">{block.flowBadge}</span>
                                  ) : block.timeoutMs ? (
                                    <span>超时 {block.timeoutMs}ms</span>
                                  ) : null}
                                </div>
                              </button>
                            );
                          })
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {selectedBlock && (
        <footer className="cv-detail-bar">
          <div className="cv-detail-bar__info">
            <strong>
              {selectedBlock.stationName} · {selectedBlock.title}（步 {selectedBlock.step}）
            </strong>
            <small>{selectedBlock.summary}</small>
            {selectedStage && selectedStage.handshakes.length > 0 && (
              <small>跨站握手 {selectedStage.handshakes.length} 项</small>
            )}
          </div>
          <div className="cv-actions">
            <button
              type="button"
              className="bp-chip-btn"
              onClick={() => onOpenTiming(selectedBlock.station)}
            >
              在时序视图中定位
            </button>
            <button
              type="button"
              className="bp-primary"
              onClick={() => onEnterStation(selectedBlock.station, selectedBlock.step)}
            >
              进入{selectedBlock.stationName}逻辑 ↗
            </button>
          </div>
        </footer>
      )}
    </section>
  );
}
