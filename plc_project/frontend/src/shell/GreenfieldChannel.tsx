/**
 * 新建工程通道容器（GreenfieldChannel · chat 驱动 + one-motif 设计系统）：
 * - 左栏：对话流（唯一入口）——资料上传 / 工艺描述 / 修改指令都在对话完成
 * - 中区：硬件拓扑（逻辑级占位，可收起/可撤销）+ 三视图画布（React Flow 拖拽 + Mermaid 投影 + 源码抽屉）
 * - 右栏：变量绑定工作台（可折叠；外部锁定 IO/DB + 内部生成变量 + 绑定步序/设备）
 * 消息真值 = 后端会话 state.messages；画布手动编辑以系统事件回流对话（chat ↔ 画布双向联动）。
 * 根节点 gf-root[data-stage] 驱动整站纸色随阶段换底（慢速交叉淡变）。
 */
import React, { useCallback, useEffect, useState } from "react";
import "@fontsource/albert-sans/400.css";
import "@fontsource/albert-sans/500.css";
import "@fontsource/albert-sans/600.css";
import type { Connection } from "@xyflow/react";
import {
  applyLinkPatch,
  beginEdit,
  confirmReceipt,
  confirmSpec,
  createDraft,
  deliverTia,
  exportDraft,
  exportMermaid,
  fetchEngineeringSummary,
  fetchState,
  fetchWhitelist,
  fileToUploadItem,
  generateProjectPackage,
  importDraft,
  loadReferenceFixture,
  loadSessionId,
  revalidate,
  saveSessionId,
  sendChat,
  updateHardware,
  uploadFiles,
  type GFDraftPayload,
  type GFState,
  type GFWhitelist,
} from "../state/greenfield";
import { GreenfieldChatFeed } from "./GreenfieldChatFeed";
import { GreenfieldGateBar } from "./GreenfieldGateBar";
import { GreenfieldLinkPanel } from "./GreenfieldLinkPanel";
import { GreenfieldPanel, toGfEdge } from "./GreenfieldPanel";
import { ToolCellCard } from "./ToolCellCard";
import { AfWorkspace } from "./AfWorkspace";
import { BlueprintWorkspace } from "./BlueprintWorkspace";
import "./greenfield.css";
import "./greenfield-studio.css";

export interface GreenfieldChannelProps {
  onBack: () => void;
  initialPrompt?: string;
}

function downloadText(filename: string, text: string): void {
  const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export const GreenfieldChannel: React.FC<GreenfieldChannelProps> = (props) => {
  const [legacy, setLegacy] = useState(false);
  return legacy
    ? <LegacyGreenfieldChannel {...props} onBack={() => setLegacy(false)} />
    : <BlueprintWorkspace onBack={props.onBack} initialPrompt={props.initialPrompt} onLegacy={() => setLegacy(true)} />;
};

const LegacyGreenfieldChannel: React.FC<GreenfieldChannelProps> = ({
  onBack,
  initialPrompt = "",
}) => {
  const [state, setState] = useState<GFState | null>(null);
  const [whitelist, setWhitelist] = useState<GFWhitelist | null>(null);
  const [sessionId, setSessionId] = useState<string>("");
  const [prompt, setPrompt] = useState(initialPrompt);
  const [selectedHwNodeId, setSelectedHwNodeId] = useState<string | null>(null);
  const [selectedTargetId, setSelectedTargetId] = useState<string>("");
  const [railOpen, setRailOpen] = useState(false);
  const [workspace, setWorkspace] = useState<"review" | "engineering" | "compiler">("review");
  const [mobilePane, setMobilePane] = useState<"chat" | "workspace">("chat");
  const [reviewMessageId, setReviewMessageId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async (sid: string) => {
    setState(await fetchState(sid));
  }, []);

  const run = useCallback(
    async (action: (sid: string) => Promise<void>) => {
      if (!sessionId || busy) return;
      setBusy(true);
      setError("");
      try {
        await action(sessionId);
        await refresh(sessionId);
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : String(caught));
      } finally {
        setBusy(false);
      }
    },
    [busy, refresh, sessionId],
  );

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const existing = loadSessionId();
        let initial = await fetchState(existing);
        // chat 驱动：不再静默自动建稿；带 initialPrompt 的入口（引导页输入）走一次对话，
        // 让首版生成也出现在消息流里。
        if (!initial.has_ir && initialPrompt.trim()) {
          initial = (await sendChat(initial.session_id, initialPrompt)).state;
        }
        if (cancelled) return;
        setState(initial);
        setSessionId(initial.session_id);
        saveSessionId(initial.session_id);
        setWhitelist(await fetchWhitelist());
      } catch (caught) {
        if (!cancelled) setError(caught instanceof Error ? caught.message : String(caught));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [initialPrompt]);

  const onFiles = async (files: File[]) => {
    if (files.length === 0) return;
    const items = await Promise.all(files.slice(0, 5).map(fileToUploadItem));
    await run(async (sid) => {
      await uploadFiles(sid, items);
    });
  };

  const onConnect = (kind: string, connection: Connection) => {
    void run(async (sid) => {
      await applyLinkPatch(sid, { op: "add_edge", edge: toGfEdge(kind, connection) });
    });
  };

  const onRemoveEdge = (edgeId: string) => {
    void run(async (sid) => {
      await applyLinkPatch(sid, { op: "remove_edge", edge_id: edgeId });
    });
  };

  if (!state) {
    return (
      <div
        className="gf-root gf-channel gf-channel--loading"
        data-ui="greenfield-channel"
      >
        {error ? `通道不可用：${error}` : "正在准备新建工程对话工作台…"}
      </div>
    );
  }

  const reviews = (state.messages ?? []).filter(message => message.kind === "tool_cell" && message.payload?.cell);
  const review = reviews.find(message => message.id === reviewMessageId) ?? reviews[reviews.length - 1];

  return (
    <div className="gf-root gf-channel gf-studio" data-stage={state.stage} data-ui="greenfield-channel"
      data-mobile-pane={mobilePane}>
      <GreenfieldGateBar
        state={state}
        onBack={onBack}
        onLoadReference={() => {
          void run(async (sid) => {
            await loadReferenceFixture(sid, prompt);
          });
        }}
        onShowSummary={() => fetchEngineeringSummary(sessionId)}
        onConfirm={() => {
          void run(async (sid) => {
            const result = await confirmSpec(sid, true);
            downloadText(`spec-${result.spec.spec_version ?? 1}.md`, result.markdown);
          });
        }}
        onGenerateProject={() => {
          void run(async (sid) => {
            await generateProjectPackage(sid);
          });
        }}
        onDeliverTia={(mode) => {
          void run(async (sid) => {
            await deliverTia(sid, mode);
          });
        }}
        onBeginEdit={() =>
          void run(async (sid) => {
            await beginEdit(sid);
          })
        }
        onExportMermaid={() => {
          void run(async (sid) => {
            const result = await exportMermaid(sid);
            downloadText("结构图.md", result.markdown);
          });
        }}
        onExportDraft={() => {
          void run(async (sid) => {
            const result = await exportDraft(sid);
            downloadText("草稿.json", JSON.stringify(result.payload, null, 2));
          });
        }}
        onImportDraft={(payload) => {
          void run(async (sid) => {
            await importDraft(sid, payload as GFDraftPayload);
          });
        }}
      />

      <nav className="gf-workspace-nav" aria-label="工程视图">
        <div className="gf-workspace-nav__project">
          <span className="gf-status-dot" />
          <strong>{review ? "KUKA 多工具作业单元" : "工艺工作台"}</strong>
          <span>{state.has_ir ? "草案已就绪" : "等待工艺描述"}</span>
        </div>
        <div className="gf-workspace-tabs">
          <button className="gf-mobile-chat-tab" aria-pressed={mobilePane === "chat"}
            onClick={() => setMobilePane("chat")}>对话</button>
          <button aria-pressed={workspace === "review"} onClick={() => {
            setWorkspace("review"); setMobilePane("workspace");
          }}>工艺审查</button>
          <button aria-pressed={workspace === "engineering"} onClick={() => {
            setWorkspace("engineering"); setMobilePane("workspace");
          }}>工程工具</button>
          <button aria-pressed={workspace === "compiler"} onClick={() => {
            setWorkspace("compiler"); setMobilePane("workspace");
          }}>工站编译</button>
        </div>
      </nav>
      <main className="gf-studio-body">
        <GreenfieldChatFeed
          state={state}
          busy={busy}
          onReview={(id) => {
            setReviewMessageId(id); setWorkspace("review"); setMobilePane("workspace");
          }}
          onSend={(text) =>
            void run(async (sid) => {
              await sendChat(sid, text);
            })
          }
          onSendFiles={(files) => void onFiles(files)}
          onSendPastedScl={(sclText) =>
            void run(async (sid) => {
              await uploadFiles(sid, [{ filename: "pasted.scl", text: sclText, kind: "db" }]);
            })
          }
          onConfirmReceipt={() =>
            void run(async (sid) => {
              await confirmReceipt(sid);
            })
          }
        />

        <section className="gf-workspace" aria-label={workspace === "review" ? "工艺审查区" : workspace === "compiler" ? "工站编译区" : "工程工具区"}>
        {workspace === "compiler" && <AfWorkspace />}
        {review && <div className="gf-review-host" hidden={workspace !== "review"}>
          <ToolCellCard key={String(review.payload.hash)} sessionId={state.session_id}
            cell={review.payload.cell as React.ComponentProps<typeof ToolCellCard>["cell"]}
            hash={String(review.payload.hash)} />
        </div>}
        {workspace === "review" && !state.has_ir ? (
          <div className="gf-workspace-empty">
            <span className="gf-workspace-empty__symbol" aria-hidden="true">↗</span>
            <h1>从一次工艺对话开始</h1>
            <p>描述设备与作业过程，工艺草案会在这里展开。</p>
            <p>你可以先上传 IO 表，再补充动作、互锁与异常处理。</p>
          </div>
        ) : (workspace === "engineering" || (workspace === "review" && !review)) && (
        <div className={railOpen ? "gf-engineering gf-engineering--rail" : "gf-engineering"}>
        <div className="gf-center-wrap">
          <button
            type="button"
            className="gf-rail-toggle"
            onClick={() => setRailOpen((v) => !v)}
            aria-expanded={railOpen}
            title={railOpen ? "收起变量工作台" : "展开变量工作台"}
          >
            {railOpen ? "收起变量台" : "变量台"}
          </button>
          <GreenfieldPanel
            views={state.views}
            ir={state.ir}
            hardware={state.hardware ?? null}
            legalKinds={whitelist?.edge_kinds ?? []}
            prompt={prompt}
            busy={busy}
            selectedHwNodeId={selectedHwNodeId}
            selectedTargetId={selectedTargetId}
            onSelectHwNode={setSelectedHwNodeId}
            onSelectTarget={setSelectedTargetId}
            onPromptChange={setPrompt}
            onGenerateDraft={() =>
              void run(async (sid) => {
                await createDraft(sid, prompt);
              })
            }
            onMountCm={(cmId, hwNodeId) =>
              void run(async (sid) => {
                await updateHardware(sid, { op: "mount_cm", cm_id: cmId, hw_node_id: hwNodeId });
              })
            }
            onUnmountCm={(cmId) =>
              void run(async (sid) => {
                await updateHardware(sid, { op: "unmount_cm", cm_id: cmId });
              })
            }
            onRemoveHwNode={(hwNodeId) =>
              void run(async (sid) => {
                await updateHardware(sid, { op: "remove_hw_node", hw_node_id: hwNodeId });
              })
            }
            onResetTopology={() =>
              void run(async (sid) => {
                await updateHardware(sid, { op: "reset_topology" });
              })
            }
            onEditStepField={(_stepId, fieldPath, value) =>
              void run(async (sid) => {
                await applyLinkPatch(sid, {
                  op: "set_ir_only_field",
                  field_path: fieldPath,
                  value,
                });
              })
            }
            onConnect={onConnect}
            onRemoveEdge={onRemoveEdge}
          />
        </div>

        {railOpen && (
          <GreenfieldLinkPanel
            whitelist={whitelist}
            report={state.report}
            state={state}
            busy={busy}
            selectedHwNodeId={selectedHwNodeId}
            selectedTargetId={selectedTargetId}
            onSelectTarget={setSelectedTargetId}
            onUploadFiles={(files) => void onFiles(Array.from(files))}
            onUploadPastedScl={(sclText) =>
              void run(async (sid) => {
                await uploadFiles(sid, [{ filename: "pasted.scl", text: sclText, kind: "db" }]);
              })
            }
            onConfirmReceipt={() =>
              void run(async (sid) => {
                await confirmReceipt(sid);
              })
            }
            onBindVar={(varKey, targetId, role) =>
              void run(async (sid) => {
                await updateHardware(sid, {
                  op: "bind_var",
                  var_key: varKey,
                  target_id: targetId,
                  role,
                });
              })
            }
            onUnbindVar={(varKey, targetId) =>
              void run(async (sid) => {
                await updateHardware(sid, {
                  op: "unbind_var",
                  var_key: varKey,
                  target_id: targetId || "",
                });
              })
            }
            onValidate={() =>
              void run(async (sid) => {
                await revalidate(sid);
              })
            }
          />
        )}
        </div>
        )}
        </section>
      </main>

      {error && (
        <div className="gf-error" role="alert">
          {error}
        </div>
      )}
      {busy && <div className="gf-busy">处理中…</div>}
    </div>
  );
};
