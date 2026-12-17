import { useEffect, useMemo, useState } from "react";
import type { BlueprintProject } from "../state/stationWorkspace";
import {
  buildCellTimingModel,
  type CellTimingArrow,
  type CellTimingBar,
  type TimingBarKind,
} from "./cellTimelineModel";
import type { Frame } from "./deviceModel";

type Props = {
  project: BlueprintProject;
  frames: Frame[];
  index: number;
  live?: boolean;
  selectedStation?: string;
  onIndex: (n: number) => void;
  onEnterStation: (station: string, step?: number) => void;
  onLocateLink?: (linkId: string) => void;
};

const BAR_COLORS: Record<TimingBarKind, { fill: string; stroke: string; text: string }> = {
  action: { fill: "#dbeafe", stroke: "#1d4ed8", text: "#1e3a8a" },
  wait: { fill: "#fef3c7", stroke: "#d97706", text: "#92400e" },
  interlock: { fill: "#fee2e2", stroke: "#dc2626", text: "#991b1b" },
  fault: { fill: "#fecaca", stroke: "#b91c1c", text: "#7f1d1d" },
  idle: { fill: "#f1f5f9", stroke: "#94a3b8", text: "#475569" },
};

const LANE_HEIGHT = 54;

export function CellTimingView({
  project,
  frames,
  index,
  live,
  selectedStation,
  onIndex,
  onEnterStation,
  onLocateLink,
}: Props) {
  const hasReplay = frames.length > 0;
  const [sourceMode, setSourceMode] = useState<"design" | "replay">(hasReplay ? "replay" : "design");
  const [zoom, setZoom] = useState<"compact" | "normal" | "wide">("normal");
  const [selectedBar, setSelectedBar] = useState<CellTimingBar | null>(null);
  const [selectedArrow, setSelectedArrow] = useState<CellTimingArrow | null>(null);

  useEffect(() => {
    if (hasReplay) setSourceMode("replay");
    else setSourceMode("design");
  }, [hasReplay]);

  const effectiveFrames = sourceMode === "replay" && hasReplay ? frames : undefined;
  const model = useMemo(
    () => buildCellTimingModel(project, effectiveFrames),
    [project, effectiveFrames],
  );

  const totalMs = Math.max(100, model.summary.estimatedCycleMs || 100);
  const baseWidth = zoom === "compact" ? 880 : zoom === "wide" ? 1800 : 1280;
  const xForMs = (ms: number) => Math.max(0, Math.min(baseWidth, (ms / totalMs) * baseWidth));
  const laneYMap = useMemo(
    () => new Map(model.lanes.map((lane, i) => [lane.station, i])),
    [model.lanes],
  );
  const labeledArrowIds = useMemo(() => {
    const shown = new Set<string>();
    let lastLabelX = -999;
    const sorted = [...model.arrows].sort((a, b) => a.atMs - b.atMs);
    for (const arrow of sorted) {
      const ax = Math.max(12, Math.min(baseWidth - 12, (arrow.atMs / totalMs) * baseWidth));
      if (ax - lastLabelX >= 72) {
        shown.add(arrow.id);
        lastLabelX = ax;
      }
    }
    return shown;
  }, [model.arrows, baseWidth, totalMs]);

  const ticks = useMemo(() => {
    const count = 6;
    return Array.from({ length: count + 1 }, (_, i) => {
      const ms = Math.round((totalMs * i) / count);
      return { ms, x: (baseWidth * i) / count };
    });
  }, [totalMs, baseWidth]);

  const svgHeight = Math.max(LANE_HEIGHT, model.lanes.length * LANE_HEIGHT);
  const replayCursorMs =
    sourceMode === "replay" && model.frameTimesMs && model.frameTimesMs.length > 0
      ? model.frameTimesMs[Math.max(0, Math.min(index, model.frameTimesMs.length - 1))] ?? 0
      : null;

  return (
    <section className="cv-shell" aria-label="单元项目时序视图">
      <header className="cv-header">
        <div className="cv-kpis">
          <div className="cv-mode-tabs" role="group" aria-label="时序数据模式">
            <button
              type="button"
              className="cv-mode-tab"
              aria-pressed={sourceMode === "design"}
              onClick={() => setSourceMode("design")}
            >
              设计态推演
            </button>
            <button
              type="button"
              className="cv-mode-tab"
              disabled={!hasReplay}
              aria-pressed={sourceMode === "replay"}
              onClick={() => hasReplay && setSourceMode("replay")}
            >
              {hasReplay ? `${live ? "实时采样" : "回放扫描"} (${frames.length})` : "实测回放（暂无）"}
            </button>
          </div>
          <span className="cv-kpi">
            {sourceMode === "replay" ? "实测时长" : "预估周期"}{" "}
            <strong>{model.summary.estimatedCycleMs} ms</strong>
          </span>
          <span className="cv-kpi">
            跨站握手 <strong>{model.summary.handshakeCount}</strong>
          </span>
          <span className={model.summary.interferenceWindows > 0 ? "cv-kpi is-danger" : "cv-kpi"}>
            干涉区占用窗口 <strong>{model.summary.interferenceWindows}</strong>
          </span>
          {model.summary.criticalStationName && (
            <span className="cv-kpi is-warn">
              关键工位 <strong>{model.summary.criticalStationName}</strong>
            </span>
          )}
        </div>

        <div className="cv-actions">
          <div className="cv-legend">
            <span><i className="cv-dot cv-dot--action" />执行动作</span>
            <span><i className="cv-dot cv-dot--wait" />等待/应答</span>
            <span><i className="cv-dot cv-dot--interlock" />干涉区(Zone_Clear=0)</span>
          </div>
          <div className="cv-mode-tabs" role="group" aria-label="时间轴缩放">
            {(
              [
                ["compact", "紧凑"],
                ["normal", "标准"],
                ["wide", "展开"],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                className="cv-mode-tab"
                aria-pressed={zoom === k}
                onClick={() => setZoom(k)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </header>

      {!model.lanes.length ? (
        <div className="bp-empty">当前单元尚未生成工站，无法构建时序图。</div>
      ) : (
        <div className="cv-gantt-wrap">
          <div className="cv-gantt-stage" style={{ gridTemplateColumns: `196px ${baseWidth}px` }}>
            <div className="cv-gantt-ruler-corner">工位泳道 ({model.lanes.length})</div>
            <div className="cv-gantt-ruler" style={{ width: baseWidth }}>
              <svg width={baseWidth} height="32" viewBox={`0 0 ${baseWidth} 32`}>
                {ticks.map((t, i) => (
                  <g key={t.ms + "-" + i}>
                    <line x1={t.x} y1={18} x2={t.x} y2={32} stroke="#94a3b8" strokeWidth="1" />
                    <text
                      x={i === ticks.length - 1 ? t.x - 4 : t.x + 4}
                      y={14}
                      fontSize="11"
                      fontFamily="IBM Plex Mono, Consolas, monospace"
                      fill="#4b5563"
                      textAnchor={i === ticks.length - 1 ? "end" : "start"}
                    >
                      {t.ms}ms
                    </text>
                  </g>
                ))}
              </svg>
            </div>

            <div className="cv-gantt-lanes">
              {model.lanes.map((lane) => (
                <div
                  key={lane.station}
                  className="cv-gantt-lane-label"
                  style={
                    selectedStation === lane.station
                      ? { background: "#eff6ff", boxShadow: "inset 3px 0 0 #1d4ed8" }
                      : undefined
                  }
                  onClick={() => onEnterStation(lane.station)}
                  title="点击进入该工位逻辑视图"
                >
                  <strong>{lane.name}</strong>
                  <small>
                    {lane.role === "process" ? "调度协调" : lane.station}
                    {lane.flowBadges.length ? ` · ${lane.flowBadges[0].badge}` : ""}
                  </small>
                </div>
              ))}
            </div>

            <div className="cv-gantt-canvas" style={{ width: baseWidth }}>
              <svg
                className="cv-gantt-svg"
                width={baseWidth}
                viewBox={`0 0 ${baseWidth} ${svgHeight}`}
                height={svgHeight}
              >
                <defs>
                  <marker
                    id="cv-arrow-head"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto-start-reverse"
                  >
                    <path d="M 0 1 L 10 5 L 0 9 z" fill="#1d4ed8" />
                  </marker>
                  <marker
                    id="cv-arrow-ack"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto-start-reverse"
                  >
                    <path d="M 0 1 L 10 5 L 0 9 z" fill="#15803d" />
                  </marker>
                </defs>

                {/* Horizontal lane bands & vertical tick gridlines */}
                {model.lanes.map((lane, i) => (
                  <g key={lane.station}>
                    <rect
                      x={0}
                      y={i * LANE_HEIGHT}
                      width={baseWidth}
                      height={LANE_HEIGHT}
                      fill={i % 2 === 1 ? "#fafbfc" : "#ffffff"}
                    />
                    <line
                      x1={0}
                      y1={(i + 1) * LANE_HEIGHT}
                      x2={baseWidth}
                      y2={(i + 1) * LANE_HEIGHT}
                      stroke="#e2e6ec"
                      strokeWidth="1"
                    />
                  </g>
                ))}
                {ticks.map((t, i) => (
                  <line
                    key={"grid-" + i}
                    x1={t.x}
                    y1={0}
                    x2={t.x}
                    y2={svgHeight}
                    stroke="#eef2f6"
                    strokeWidth="1"
                  />
                ))}

                {/* Translucent Interference Zone Bands */}
                {model.zoneBands.map((zb) => {
                  const x1 = xForMs(zb.startMs);
                  const x2 = Math.max(x1 + 6, xForMs(zb.endMs));
                  return (
                    <g key={zb.id}>
                      <rect
                        x={x1}
                        y={0}
                        width={x2 - x1}
                        height={svgHeight}
                        fill="rgba(220, 38, 38, 0.08)"
                        stroke="rgba(220, 38, 38, 0.35)"
                        strokeDasharray="3 3"
                      />
                    </g>
                  );
                })}

                {/* Station Step Bars */}
                {model.bars.map((bar) => {
                  const laneIdx = laneYMap.get(bar.station);
                  if (laneIdx === undefined) return null;
                  const x = xForMs(bar.startMs);
                  const w = Math.max(8, xForMs(bar.startMs + bar.durationMs) - x);
                  const y = laneIdx * LANE_HEIGHT + 12;
                  const h = 30;
                  const palette = BAR_COLORS[bar.kind];
                  const capW =
                    sourceMode === "design" && bar.timeoutMs && bar.timeoutMs > bar.durationMs
                      ? Math.max(w, Math.min(baseWidth - x, xForMs(bar.startMs + Math.min(bar.timeoutMs, totalMs * 0.45)) - x))
                      : null;
                  const isChosen = selectedBar?.id === bar.id;
                  return (
                    <g
                      key={bar.id}
                      className="cv-gantt-bar"
                      onClick={() => {
                        setSelectedBar(bar);
                        setSelectedArrow(null);
                        if (sourceMode === "replay" && bar.frameStartIndex != null) {
                          onIndex(bar.frameStartIndex);
                        }
                      }}
                      onDoubleClick={() => onEnterStation(bar.station, bar.step)}
                    >
                      {capW && capW > w + 4 && (
                        <rect
                          x={x}
                          y={y + 6}
                          width={capW}
                          height={18}
                          rx={3}
                          fill="none"
                          stroke="#d97706"
                          strokeWidth="1"
                          strokeDasharray="3 2"
                          opacity="0.65"
                        />
                      )}
                      <rect
                        className="cv-bar-fill"
                        x={x}
                        y={y}
                        width={w}
                        height={h}
                        rx={4}
                        fill={palette.fill}
                        stroke={isChosen ? "#111827" : palette.stroke}
                        strokeWidth={isChosen ? 2 : 1.2}
                      />
                      {w > 34 && (
                        <text
                          x={x + 6}
                          y={y + 19}
                          fontSize="11"
                          fontWeight="600"
                          fill={palette.text}
                          clipPath="inset(0)"
                        >
                          {bar.step}·{bar.label.slice(0, Math.max(3, Math.floor((w - 14) / 10)))}
                        </text>
                      )}
                    </g>
                  );
                })}

                {/* Cross-Lane Handshake Arrows */}
                {model.arrows.map((arrow) => {
                  const fromIdx = laneYMap.get(arrow.fromStation);
                  const toIdx = laneYMap.get(arrow.toStation);
                  if (fromIdx === undefined || toIdx === undefined || fromIdx === toIdx) return null;
                  const x = Math.max(12, Math.min(baseWidth - 12, xForMs(arrow.atMs)));
                  const y1 = fromIdx * LANE_HEIGHT + LANE_HEIGHT / 2;
                  const y2 = toIdx * LANE_HEIGHT + LANE_HEIGHT / 2;
                  const isAck = arrow.role === "ack";
                  const color = isAck ? "#15803d" : "#1d4ed8";
                  const midY = (y1 + y2) / 2;
                  return (
                    <g
                      key={arrow.id}
                      className="cv-gantt-arrow"
                      onClick={() => {
                        setSelectedArrow(arrow);
                        setSelectedBar(null);
                      }}
                    >
                      <title>{`${arrow.fromStation}.${arrow.label} → ${arrow.toStation} (${arrow.atMs}ms)`}</title>
                      <line
                        x1={x}
                        y1={y1}
                        x2={x}
                        y2={y2 > y1 ? y2 - 6 : y2 + 6}
                        stroke={color}
                        strokeWidth={selectedArrow?.id === arrow.id ? 2.5 : 1.6}
                        strokeDasharray={isAck ? "4 2" : undefined}
                        markerEnd={isAck ? "url(#cv-arrow-ack)" : "url(#cv-arrow-head)"}
                      />
                      {(labeledArrowIds.has(arrow.id) || selectedArrow?.id === arrow.id) && (
                        <>
                          <rect
                            x={Math.min(baseWidth - 78, x + 4)}
                            y={midY - 8}
                            width={74}
                            height={16}
                            rx={3}
                            fill="#ffffff"
                            stroke={color}
                            strokeWidth="0.8"
                            opacity="0.95"
                          />
                          <text
                            x={Math.min(baseWidth - 74, x + 8)}
                            y={midY + 4}
                            fontSize="10"
                            fontFamily="IBM Plex Mono, Consolas, monospace"
                            fill={color}
                          >
                            {arrow.label.slice(0, 11)}
                          </text>
                        </>
                      )}
                    </g>
                  );
                })}

                {/* Replay Active Frame Cursor */}
                {replayCursorMs != null && (
                  <line
                    x1={xForMs(replayCursorMs)}
                    y1={0}
                    x2={xForMs(replayCursorMs)}
                    y2={svgHeight}
                    stroke="#b91c1c"
                    strokeWidth="2"
                  />
                )}
              </svg>
            </div>
          </div>
        </div>
      )}

      <footer className="cv-detail-bar">
        {selectedBar ? (
          <>
            <div className="cv-detail-bar__info">
              <strong>
                {selectedBar.stationName} · 第 {selectedBar.step} 步 {selectedBar.label}
              </strong>
              <small>
                起点 {selectedBar.startMs}ms · 预计耗时 {selectedBar.durationMs}ms
                {selectedBar.timeoutMs ? ` · 超时上限 ${selectedBar.timeoutMs}ms` : ""}
                {selectedBar.isZoneOccupied ? " · 干涉区占用中" : ""}
              </small>
            </div>
            <div className="cv-actions">
              <button
                type="button"
                className="bp-primary"
                onClick={() => onEnterStation(selectedBar.station, selectedBar.step)}
              >
                进入工位逻辑 ↗
              </button>
            </div>
          </>
        ) : selectedArrow ? (
          <>
            <div className="cv-detail-bar__info">
              <strong>
                握手信号 {selectedArrow.fromStation} → {selectedArrow.toStation}（{selectedArrow.label}）
              </strong>
              <small>触发时刻 {selectedArrow.atMs}ms</small>
            </div>
            <div className="cv-actions">
              {selectedArrow.linkId && onLocateLink && (
                <button
                  type="button"
                  className="bp-chip-btn"
                  onClick={() => onLocateLink(selectedArrow.linkId!)}
                >
                  在逻辑视图定位连线 ↗
                </button>
              )}
              <button
                type="button"
                className="bp-primary"
                onClick={() => onEnterStation(selectedArrow.fromStation, selectedArrow.fromStep)}
              >
                进入发送端工位 ↗
              </button>
            </div>
          </>
        ) : (
          <div className="cv-detail-bar__info">
            <small>
              {model.summary.bottleneckStep
                ? `当前最长阶段：${model.summary.bottleneckStep.stationName} 第 ${model.summary.bottleneckStep.step} 步（${model.summary.bottleneckStep.durationMs}ms）。单击甘特条或握手箭头可下钻查看。`
                : "单击甘特条或握手箭头可下钻至对应工位逻辑或端口契约。"}
            </small>
          </div>
        )}
      </footer>
    </section>
  );
}

export function MiniTimingBar({
  frames,
  index,
  live,
  onIndex,
  onOpenFullTiming,
}: {
  frames: Frame[];
  index: number;
  live?: boolean;
  onIndex: (n: number) => void;
  onOpenFullTiming: () => void;
}) {
  if (!frames.length) return null;
  const clamped = Math.max(0, Math.min(index, frames.length - 1));
  const frame = frames[clamped];
  return (
    <div className="cv-mini-bar" role="region" aria-label="快速时序同步条">
      <strong>{live ? "实时采样" : "回放扫描"} #{(frame?.scan ?? clamped) + 1} / {frames.length}</strong>
      <button
        type="button"
        className="bp-chip-btn"
        disabled={clamped <= 0}
        onClick={() => onIndex(clamped - 1)}
      >
        ‹
      </button>
      <input
        type="range"
        aria-label="同步时序位置"
        min={0}
        max={frames.length - 1}
        value={clamped}
        onChange={(e) => onIndex(Number(e.target.value))}
      />
      <button
        type="button"
        className="bp-chip-btn"
        disabled={clamped >= frames.length - 1}
        onClick={() => onIndex(clamped + 1)}
      >
        ›
      </button>
      <button type="button" className="bp-chip-btn" onClick={onOpenFullTiming}>
        展开单元时序 ↗
      </button>
    </div>
  );
}
