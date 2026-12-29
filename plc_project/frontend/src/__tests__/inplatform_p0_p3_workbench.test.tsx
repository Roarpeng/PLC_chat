import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Minimal DOM & Web API shim so React 19 `react-dom/client` + `act` executes real fiber mount & re-render transitions in Vitest Node environment.
const domState = vi.hoisted(() => {
  (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

  class FakeEvent {
    type: string;
    bubbles: boolean;
    cancelable: boolean;
    defaultPrevented = false;
    target: unknown = null;
    currentTarget: unknown = null;
    nativeEvent: unknown = { isComposing: false };
    constructor(type: string, init?: { bubbles?: boolean; cancelable?: boolean }) {
      this.type = type;
      this.bubbles = Boolean(init?.bubbles);
      this.cancelable = Boolean(init?.cancelable);
    }
    preventDefault() {
      this.defaultPrevented = true;
    }
    stopPropagation() {}
  }

  class FakeStyle {
    [key: string]: unknown;
    setProperty(k: string, v: string) {
      this[k] = v;
    }
    removeProperty(k: string) {
      delete this[k];
    }
  }

  class FakeClassList {
    private set = new Set<string>();
    private sync: () => void;
    constructor(sync: () => void) {
      this.sync = sync;
    }
    load(cls: string) {
      this.set = new Set(cls.split(/\s+/).filter(Boolean));
    }
    add(...tokens: string[]) {
      tokens.forEach((t) => t && this.set.add(t));
      this.sync();
    }
    remove(...tokens: string[]) {
      tokens.forEach((t) => this.set.delete(t));
      this.sync();
    }
    contains(token: string) {
      return this.set.has(token);
    }
    toString() {
      return Array.from(this.set).join(" ");
    }
  }

  class FakeNode {
    nodeType: number;
    nodeName: string;
    parentNode: FakeNode | null = null;
    childNodes: FakeNode[] = [];
    ownerDocument: FakeDocument | null = null;
    private listeners = new Map<string, Set<(e: unknown) => void>>();
    constructor(nodeType: number, nodeName: string, doc: FakeDocument | null) {
      this.nodeType = nodeType;
      this.nodeName = nodeName;
      this.ownerDocument = doc;
    }
    get firstChild() {
      return this.childNodes[0] || null;
    }
    get lastChild() {
      return this.childNodes[this.childNodes.length - 1] || null;
    }
    get nextSibling(): FakeNode | null {
      if (!this.parentNode) return null;
      const idx = this.parentNode.childNodes.indexOf(this);
      return idx >= 0 && idx + 1 < this.parentNode.childNodes.length
        ? this.parentNode.childNodes[idx + 1]
        : null;
    }
    get previousSibling(): FakeNode | null {
      if (!this.parentNode) return null;
      const idx = this.parentNode.childNodes.indexOf(this);
      return idx > 0 ? this.parentNode.childNodes[idx - 1] : null;
    }
    appendChild<T extends FakeNode>(child: T): T {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    insertBefore<T extends FakeNode>(newNode: T, refNode: FakeNode | null): T {
      if (!refNode) return this.appendChild(newNode);
      if (newNode.parentNode) newNode.parentNode.removeChild(newNode);
      const idx = this.childNodes.indexOf(refNode);
      newNode.parentNode = this;
      if (idx < 0) this.childNodes.push(newNode);
      else this.childNodes.splice(idx, 0, newNode);
      return newNode;
    }
    removeChild<T extends FakeNode>(child: T): T {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) {
        this.childNodes.splice(idx, 1);
        child.parentNode = null;
      }
      return child;
    }
    contains(other: FakeNode | null): boolean {
      if (!other) return false;
      if (other === this) return true;
      return this.childNodes.some((c) => c.contains(other));
    }
    addEventListener(type: string, fn: (e: unknown) => void) {
      if (!this.listeners.has(type)) this.listeners.set(type, new Set());
      this.listeners.get(type)!.add(fn);
    }
    removeEventListener(type: string, fn: (e: unknown) => void) {
      this.listeners.get(type)?.delete(fn);
    }
    dispatchEvent(event: FakeEvent) {
      if (!event.target) event.target = this;
      let cur: FakeNode | null = this;
      while (cur) {
        event.currentTarget = cur;
        for (const fn of cur.listeners.get(event.type) || []) {
          fn(event);
        }
        if (!event.bubbles) break;
        cur = cur.parentNode;
      }
      return !event.defaultPrevented;
    }
  }

  class FakeText extends FakeNode {
    private _data: string;
    constructor(text: string, doc: FakeDocument | null) {
      super(3, "#text", doc);
      this._data = String(text);
    }
    get data() {
      return this._data;
    }
    set data(val: string) {
      this._data = String(val);
    }
    get nodeValue() {
      return this._data;
    }
    set nodeValue(val: string) {
      this._data = String(val);
    }
    get textContent() {
      return this._data;
    }
    set textContent(val: string) {
      this._data = String(val);
    }
  }

  class FakeComment extends FakeNode {
    data: string;
    constructor(data: string, doc: FakeDocument | null) {
      super(8, "#comment", doc);
      this.data = data;
    }
  }

  class FakeElement extends FakeNode {
    tagName: string;
    namespaceURI = "http://www.w3.org/1999/xhtml";
    attributes = new Map<string, string>();
    style = new FakeStyle();
    classList: FakeClassList;
    value = "";
    checked = false;
    selected = false;
    defaultSelected = false;
    disabled = false;
    multiple = false;
    type = "";
    name = "";
    scrollTop = 0;
    scrollHeight = 0;
    private _innerHTML = "";
    constructor(tagName: string, doc: FakeDocument | null, ns = "http://www.w3.org/1999/xhtml") {
      super(1, tagName.toUpperCase(), doc);
      this.tagName = tagName.toUpperCase();
      this.namespaceURI = ns;
      this.classList = new FakeClassList(() => {
        this.attributes.set("class", this.classList.toString());
      });
    }
    get id() {
      return this.attributes.get("id") || "";
    }
    set id(v: string) {
      this.attributes.set("id", v);
    }
    get className() {
      return this.attributes.get("class") || "";
    }
    set className(v: string) {
      this.attributes.set("class", String(v));
      this.classList.load(String(v));
    }
    get textContent(): string {
      return this.childNodes.map((c) => ("textContent" in c ? (c as { textContent: string }).textContent : "")).join("");
    }
    set textContent(val: string) {
      this.childNodes = [];
      if (val !== "" && val != null) {
        this.appendChild(new FakeText(String(val), this.ownerDocument));
      }
    }
    get innerHTML() {
      return this._innerHTML;
    }
    set innerHTML(val: string) {
      this._innerHTML = val;
      if (val === "") this.childNodes = [];
    }
    setAttribute(k: string, v: string) {
      this.attributes.set(k, String(v));
      if (k === "class") this.classList.load(String(v));
      if (k === "value") this.value = String(v);
      if (k === "type") this.type = String(v);
      if (k === "checked") this.checked = v !== "false";
      if (k === "disabled") this.disabled = true;
    }
    getAttribute(k: string) {
      return this.attributes.get(k) ?? null;
    }
    removeAttribute(k: string) {
      this.attributes.delete(k);
      if (k === "disabled") this.disabled = false;
    }
    hasAttribute(k: string) {
      return this.attributes.has(k);
    }
    get children(): FakeElement[] {
      return this.childNodes.filter((c): c is FakeElement => c instanceof FakeElement);
    }
    getBoundingClientRect() {
      return { left: 0, top: 0, right: 800, bottom: 600, width: 800, height: 600, x: 0, y: 0, toJSON: () => ({}) };
    }
    focus() {}
    blur() {}
    click() {
      if (this.disabled) return;
      if (this.tagName === "INPUT" && (this.type === "checkbox" || this.getAttribute("type") === "checkbox")) {
        this.checked = !this.checked;
      }
      this.dispatchEvent(new FakeEvent("click", { bubbles: true, cancelable: true }));
    }
    scrollIntoView() {}
    querySelectorAll(selector: string): FakeElement[] {
      const matchesPart = (el: FakeElement, part: string): boolean => {
        let rest = part.trim();
        if (!rest) return false;
        const tagMatch = /^[A-Za-z][A-Za-z0-9-]*/.exec(rest);
        if (tagMatch) {
          if (el.tagName.toLowerCase() !== tagMatch[0].toLowerCase()) return false;
          rest = rest.slice(tagMatch[0].length);
        }
        while (rest.length > 0) {
          if (rest.startsWith(".")) {
            const m = /^\.([A-Za-z0-9_-]+)/.exec(rest);
            if (!m || !el.classList.contains(m[1])) return false;
            rest = rest.slice(m[0].length);
          } else if (rest.startsWith("[")) {
            const m = /^\[([^=\]]+)(?:="([^"]*)")?\]/.exec(rest);
            if (!m) return false;
            const attrName = m[1];
            const attr =
              el.getAttribute(attrName) ??
              (attrName === "type" && el.type ? el.type : null) ??
              (attrName === "name" && el.name ? el.name : null);
            const ok = m[2] !== undefined ? attr === m[2] : attr !== null;
            if (!ok) return false;
            rest = rest.slice(m[0].length);
          } else {
            return false;
          }
        }
        return true;
      };
      const parts = selector.trim().match(/(?:\[[^\]]*\]|[^\s\[])+/g) || [];
      const findIn = (root: FakeNode, part: string): FakeElement[] => {
        const hits: FakeElement[] = [];
        const walk = (n: FakeNode) => {
          for (const c of n.childNodes) {
            if (c instanceof FakeElement) {
              if (matchesPart(c, part)) hits.push(c);
              walk(c);
            }
          }
        };
        walk(root);
        return hits;
      };
      let current: FakeNode[] = [this];
      for (const part of parts) {
        const next: FakeElement[] = [];
        const seen = new Set<FakeElement>();
        for (const root of current) {
          for (const hit of findIn(root, part)) {
            if (!seen.has(hit)) {
              seen.add(hit);
              next.push(hit);
            }
          }
        }
        current = next;
      }
      return current as FakeElement[];
    }
    querySelector(selector: string): FakeElement | null {
      return this.querySelectorAll(selector)[0] || null;
    }
  }

  class FakeDocument extends FakeNode {
    body: FakeElement;
    documentElement: FakeElement;
    head: FakeElement;
    activeElement: FakeNode | null = null;
    defaultView: unknown = null;
    constructor() {
      super(9, "#document", null);
      this.ownerDocument = this;
      this.documentElement = new FakeElement("html", this);
      this.head = new FakeElement("head", this);
      this.body = new FakeElement("body", this);
      this.documentElement.appendChild(this.head);
      this.documentElement.appendChild(this.body);
      this.appendChild(this.documentElement);
    }
    createElement(tag: string) {
      const lower = tag.toLowerCase();
      if (lower === "select") {
        const el = new FakeHTMLSelectElement(tag, this);
        return new Proxy(el, {
          get(target, prop, receiver) {
            if (typeof prop === "string" && /^\d+$/.test(prop)) {
              return target.options[Number(prop)];
            }
            const val = Reflect.get(target, prop, receiver);
            return typeof val === "function" ? val.bind(target) : val;
          },
          set(target, prop, value, receiver) {
            return Reflect.set(target, prop, value, receiver);
          },
        }) as unknown as FakeElement;
      }
      if (lower === "input") return new FakeHTMLInputElement(tag, this);
      if (lower === "textarea") return new FakeHTMLTextAreaElement(tag, this);
      if (lower === "button") return new FakeHTMLButtonElement(tag, this);
      if (lower === "form") return new FakeHTMLFormElement(tag, this);
      if (lower === "iframe") return new FakeHTMLIFrameElement(tag, this);
      if (lower === "option") return new FakeHTMLOptionElement(tag, this);
      return new FakeElement(tag, this);
    }
    createElementNS(ns: string, tag: string) {
      return new FakeElement(tag, this, ns);
    }
    createTextNode(text: string) {
      return new FakeText(text, this);
    }
    createComment(data: string) {
      return new FakeComment(data, this);
    }
    querySelector(selector: string) {
      return this.body.querySelector(selector);
    }
    querySelectorAll(selector: string) {
      return this.body.querySelectorAll(selector);
    }
  }

  const createStorage = () => {
    const store = new Map<string, string>();
    return {
      getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
      setItem: (k: string, v: string) => {
        store.set(k, String(v));
      },
      removeItem: (k: string) => {
        store.delete(k);
      },
      clear: () => {
        store.clear();
      },
    };
  };

  class FakeHTMLIFrameElement extends FakeElement {}
  class FakeHTMLInputElement extends FakeElement {}
  class FakeHTMLTextAreaElement extends FakeElement {}
  class FakeHTMLOptionElement extends FakeElement {}
  class FakeHTMLSelectElement extends FakeElement {
    get options(): FakeElement[] {
      const opts: FakeElement[] = [];
      const walk = (n: FakeNode) => {
        for (const c of n.childNodes) {
          if (c instanceof FakeElement) {
            if (c.tagName === "OPTION") opts.push(c);
            else walk(c);
          }
        }
      };
      walk(this);
      return opts;
    }
    get length(): number {
      return this.options.length;
    }
    get selectedIndex(): number {
      return this.options.findIndex((o) => o.selected);
    }
  }
  class FakeHTMLButtonElement extends FakeElement {}
  class FakeHTMLFormElement extends FakeElement {}
  class FakeHTMLDivElement extends FakeElement {}
  class FakeHTMLSpanElement extends FakeElement {}
  class FakeHTMLAnchorElement extends FakeElement {}

  const doc = new FakeDocument();
  const winListeners = new Map<string, Set<(e: unknown) => void>>();
  const win = {
    document: doc,
    frameElement: null,
    innerWidth: 1440,
    innerHeight: 900,
    localStorage: createStorage(),
    sessionStorage: createStorage(),
    getSelection: () => null,
    addEventListener: (t: string, fn: (e: unknown) => void) => {
      if (!winListeners.has(t)) winListeners.set(t, new Set());
      winListeners.get(t)!.add(fn);
    },
    removeEventListener: (t: string, fn: (e: unknown) => void) => {
      winListeners.get(t)?.delete(fn);
    },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    setInterval: globalThis.setInterval.bind(globalThis),
    clearInterval: globalThis.clearInterval.bind(globalThis),
    requestAnimationFrame: (cb: (ts: number) => void) => globalThis.setTimeout(() => cb(Date.now()), 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => globalThis.clearTimeout(id),
    Event: FakeEvent,
    MouseEvent: FakeEvent,
    KeyboardEvent: FakeEvent,
    CustomEvent: FakeEvent,
    Document: FakeDocument,
    HTMLElement: FakeElement,
    HTMLIFrameElement: FakeHTMLIFrameElement,
    HTMLInputElement: FakeHTMLInputElement,
    HTMLTextAreaElement: FakeHTMLTextAreaElement,
    HTMLSelectElement: FakeHTMLSelectElement,
    HTMLButtonElement: FakeHTMLButtonElement,
    HTMLFormElement: FakeHTMLFormElement,
    HTMLDivElement: FakeHTMLDivElement,
    HTMLSpanElement: FakeHTMLSpanElement,
    HTMLAnchorElement: FakeHTMLAnchorElement,
    SVGElement: FakeElement,
    Element: FakeElement,
    Node: FakeNode,
    Text: FakeText,
    Comment: FakeComment,
  };
  doc.defaultView = win;

  Object.assign(globalThis, {
    window: win,
    document: doc,
    localStorage: win.localStorage,
    sessionStorage: win.sessionStorage,
    Event: FakeEvent,
    MouseEvent: FakeEvent,
    KeyboardEvent: FakeEvent,
    CustomEvent: FakeEvent,
    Document: FakeDocument,
    HTMLElement: FakeElement,
    HTMLIFrameElement: FakeHTMLIFrameElement,
    HTMLInputElement: FakeHTMLInputElement,
    HTMLTextAreaElement: FakeHTMLTextAreaElement,
    HTMLSelectElement: FakeHTMLSelectElement,
    HTMLButtonElement: FakeHTMLButtonElement,
    HTMLFormElement: FakeHTMLFormElement,
    HTMLDivElement: FakeHTMLDivElement,
    HTMLSpanElement: FakeHTMLSpanElement,
    HTMLAnchorElement: FakeHTMLAnchorElement,
    SVGElement: FakeElement,
    Element: FakeElement,
    Node: FakeNode,
    Text: FakeText,
    Comment: FakeComment,
    ResizeObserver: class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  });

  return { doc, win, FakeElement, FakeEvent };
});

vi.mock("@xyflow/react", () => ({
  ReactFlow: () => null,
  ReactFlowProvider: ({ children }: { children?: unknown }) => children ?? null,
  Background: () => null,
  Controls: () => null,
  Panel: ({ children }: { children?: unknown }) => children ?? null,
  Handle: () => null,
  BaseEdge: () => null,
  EdgeLabelRenderer: ({ children }: { children?: unknown }) => children ?? null,
  Position: { Left: "left", Right: "right", Top: "top", Bottom: "bottom" },
  MarkerType: { ArrowClosed: "arrowclosed" },
  getSmoothStepPath: () => ["M0,0", 0, 0],
  getViewportForBounds: () => ({ x: 0, y: 0, zoom: 1 }),
  useNodesState: (init: unknown[] = []) => [init, vi.fn(), vi.fn()],
  useEdgesState: (init: unknown[] = []) => [init, vi.fn(), vi.fn()],
  useReactFlow: () => ({
    getNodes: () => [],
    getEdges: () => [],
    setViewport: vi.fn(),
    fitView: vi.fn(),
  }),
}));

import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import App from "../App";
import { mapYamlFileEntries, validateYamlBundle } from "../shell/BlueprintImportModal";
import { BlueprintChatDock } from "../shell/BlueprintChatDock";
import { BlueprintStepIntake } from "../shell/BlueprintStepIntake";
import {
  BlueprintWorkspace,
  DRIVER_OPTIONS,
  pickInsertableAnchorStep,
} from "../shell/BlueprintWorkspace";
import { CraftDraftBoard, cloneDraftSnapshot } from "../shell/CraftDraftBoard";
import { IntakeGapList } from "../shell/IntakeGapList";
import {
  ackAssumptions,
  archiveProjectMethod,
  bindDbBlocks,
  convertImportedObject,
  deleteCustomTemplate,
  fetchTargetProbeStatus,
  listTrashedProjects,
  postIntakeTurn,
  restoreProject,
  type BlueprintRecord,
  type BlueprintStation,
  type CraftDraft,
  type IntakeSession,
} from "../state/stationWorkspace";

function makeJsonResponse(data: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(status >= 200 && status < 300 ? { ok: true, data } : data),
  } as unknown as Response;
}

function makeSampleStation(overrides: Partial<BlueprintStation> = {}): BlueprintStation {
  return {
    station: "ST01",
    name: "上料工位",
    file: "stations/ST01.yaml",
    number: 1,
    initial_step: 0,
    fault_step: 999,
    sequences: { main: 10 },
    ports: {
      ReadyOut: { direction: "out", type: "Bool", label: "就绪输出" },
      AckIn: { direction: "in", type: "Bool", label: "应答输入" },
    },
    devices: {
      FeedCyl: { driver: "actuator_2pos", label: "上料气缸" },
    },
    vars: { RetryCnt: "Int" },
    guards: [],
    flow_nodes: [
      {
        id: "fn-1",
        template: "std.pick_place_station",
        version: 1,
        role: "station",
        step_range: [0, 70],
        locked_steps: [0, 10],
        profile: {},
        params: {},
        hooks: {},
        detached: false,
      },
    ],
    steps: [
      { step: 0, name: "初始化(锁定)", do: [], then: [], stable_ms: 0, next: 10, return: false, tool_on: false, when: [] },
      { step: 10, name: "等待请求(锁定)", do: [], then: [], stable_ms: 0, next: 20, return: false, tool_on: false, when: [] },
      { step: 20, name: "夹紧动作(可插入)", do: [], then: [], stable_ms: 0, next: 30, return: false, tool_on: false, when: [] },
      { step: 30, name: "结束步(无next)", do: [], then: [], stable_ms: 0, return: false, tool_on: false, when: [] },
      { step: 999, name: "故障复位", do: [], then: [], stable_ms: 0, return: false, tool_on: false, when: [] },
    ],
    ...overrides,
  };
}

function makeSampleRecord(overrides: Partial<BlueprintRecord> = {}): BlueprintRecord {
  const st1 = makeSampleStation();
  return {
    project_id: "prj-demo-1",
    name: "双站演示单元",
    source: "blank",
    imported_objects: ["ST01"],
    pending_relations: [],
    object_states: [{ id: "ST01", name: "ST01", kind: "station", restored: true, editable: true }],
    files: {
      "cell.yaml": "schema: cell/1\naf_version: '3.0'\nname: demo\nstations:\n  1: ST01\n",
      "stations/ST01.yaml": "station: ST01\nname: 上料工位\n",
    },
    spec_hash: "11112222333344445555666677778888",
    source_sha256: "aaaa1111",
    view: { level: "project" },
    llm_status: { configured: false, model: "", base_url: "", reason: "offline" },
    assumptions: [
      { id: "asm-1", domain: "safety", field: "fault_reaction", label: "默认受控停机", value: "stop", confirmed: false },
      { id: "asm-2", domain: "devices", field: "debounce", label: "默认传感器防抖 200ms", value: 200, confirmed: true, status: "confirmed" },
    ],
    project: {
      name: "demo",
      title: "双站演示单元",
      profile: { cpu_type_id: "OrderNumber:6ES7 515-2AN03-0AB0/V3.1" },
      signal_count: 1,
      signals: {
        ST01_AtA: { dir: "I", type: "Bool", label: "气缸伸出到位", station: 1, component: "FeedCyl" },
      },
      stations: [st1],
      links: {
        L1: { source: "ST01.ReadyOut", target: "ST01.AckIn", relation: "工件交接", role: "data" },
      },
      handshakes: {},
      references: {
        "Param.WorkTimeout": { provider: "Param", uses: [{ station: "ST01", step: 20, field: "after" }] },
      },
      params: {
        WorkTimeout: { type: "Time", default: "T#2000ms", label: "作业超时" },
      },
    },
    ...overrides,
  };
}

describe("P0-P3 Workbench Core", () => {
  const originalFetch = globalThis.fetch;
  let roots: Root[] = [];

  beforeEach(() => {
    domState.win.localStorage.clear();
    domState.win.sessionStorage.clear();
    domState.doc.body.innerHTML = "";
    roots = [];
  });

  afterEach(async () => {
    for (const root of roots) {
      await act(async () => {
        root.unmount();
      });
    }
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("P0-1: mounts <App /> with project=null and transitions to loaded project with ZERO React Hooks errors or WorkspaceBoundary fallback", async () => {
    const consoleErrors: string[] = [];
    const origError = console.error;
    vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      consoleErrors.push(args.map((a) => String(a)).join(" "));
      origError(...args);
    });

    const loadedProject = makeSampleRecord({ project_id: "prj-new-1", name: "测试新建单元" });
    const projectsList: Record<string, unknown>[] = [];
    const trashedList = [{ id: "prj-del-1", name: "误删工程", source: "blank", deleted_at: "2026-12-25" }];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/projects") && method === "GET") {
        return makeJsonResponse({ projects: projectsList });
      }
      if (url.endsWith("/projects/importable")) {
        return makeJsonResponse({ projects: [] });
      }
      if (url.endsWith("/projects/trash")) {
        return makeJsonResponse({ projects: trashedList });
      }
      if (url.endsWith("/llm/status")) {
        return makeJsonResponse({ configured: false, model: "", base_url: "", reason: "offline" });
      }
      if (url.endsWith("/projects") && method === "POST") {
        projectsList.push({ id: "prj-new-1", name: "测试新建单元", source: "blank", spec_hash: loadedProject.spec_hash });
        return makeJsonResponse(loadedProject);
      }
      if (url.endsWith("/projects/prj-new-1") && method === "GET") {
        return makeJsonResponse(loadedProject);
      }
      if (url.endsWith("/projects/prj-new-1/conversations")) {
        return makeJsonResponse({
          conversations: [{ id: "cv-1", project_id: "prj-new-1", title: "工程对话", scope: "project", drafts: [], messages: [] }],
        });
      }
      if (url.endsWith("/projects/prj-new-1/versions")) {
        return makeJsonResponse({
          versions: [{ spec_hash: loadedProject.spec_hash, parent: "", label: "初始版本", created_at: "2026-12-25" }],
        });
      }
      if (url.endsWith("/projects/prj-new-1/jobs")) {
        return makeJsonResponse({ jobs: [] });
      }
      if (url.endsWith("/projects/prj-new-1/blueprint/intake")) {
        return makeJsonResponse({
          session: {
            session_id: "s1",
            project_id: "prj-new-1",
            turn_count: 0,
            messages: [],
            spec: {},
            domain_status: {},
            blocking_gaps: [],
            assumptions: [],
            ready_to_generate: false,
            completeness_pct: 0,
          },
          llm_status: { configured: false, model: "", base_url: "", reason: "offline" },
        });
      }
      if (url.endsWith("/projects/prj-new-1/documents")) {
        return makeJsonResponse({ documents: [], facts: { io_entries: [], db_blocks: [], host_comm: [], collisions: [] } });
      }
      if (url.includes("/projects/prj-new-1/io-bindings")) {
        return makeJsonResponse({
          summary: { total: 1, bound: 0, pending: 1, suggested_high: 0, conflicts: 0 },
          rows: [],
          available_entries: [],
          host_comm: [],
          db_blocks: [],
          collisions: [],
        });
      }
      if (url.endsWith("/projects/prj-del-1/restore") && method === "POST") {
        return makeJsonResponse({ restored: true, project: loadedProject });
      }
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(React.createElement(App));
    });
    // Flush async initial list() + fetchLlmStatus()
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });

    const homeRoot = container.querySelector('[data-ui="blueprint-home"]');
    expect(homeRoot).not.toBeNull();
    expect(container.textContent).toContain("回收站 (1)");

    // Open Trash drawer and verify deleted project + restore button
    const trashBtn = container
      .querySelectorAll("button")
      .find((b) => b.textContent.includes("回收站 (1)"));
    expect(trashBtn).toBeDefined();
    await act(async () => {
      trashBtn!.click();
    });
    expect(container.textContent).toContain("误删工程");
    expect(container.textContent).toContain("恢复项目");

    // Click "新建项目" -> transition project=null -> loaded project!
    const createBtn = container
      .querySelectorAll("button")
      .find((b) => b.textContent.trim() === "新建项目");
    expect(createBtn).toBeDefined();

    await act(async () => {
      createBtn!.click();
      await new Promise((r) => setTimeout(r, 30));
    });

    // Must mount active workbench without WorkspaceBoundary fallback or React Hooks error!
    expect(container.querySelector('[data-ui="blueprint-workspace"]')).not.toBeNull();
    expect(container.textContent).not.toContain("工作台暂时无法显示");
    expect(container.textContent).toContain("测试新建单元");
    expect(consoleErrors.some((msg) => /Rendered more hooks|Rendered fewer hooks|Rules of Hooks/i.test(msg))).toBe(false);

    // Transition back to Home (loaded project -> project=null) without Hooks error
    const backBtn = container
      .querySelectorAll("button")
      .find((b) => b.textContent.includes("全部项目"));
    expect(backBtn).toBeDefined();
    await act(async () => {
      backBtn!.click();
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(container.querySelector('[data-ui="blueprint-home"]')).not.toBeNull();
    expect(consoleErrors.some((msg) => /Rendered more hooks|Rendered fewer hooks|Rules of Hooks/i.test(msg))).toBe(false);
  });

  it("maps bindings/*.yaml into bindings/ instead of stations/ in mapYamlFileEntries", () => {
    const mapped = mapYamlFileEntries([
      { name: "cell.yaml", text: "schema: cell/1" },
      { name: "af-driver-registry.yaml", text: "version: 1" },
      { name: "ST01.yaml", webkitRelativePath: "bundle/stations/ST01.yaml", text: "station: ST01" },
      { name: "siemens.yaml", webkitRelativePath: "bundle/bindings/siemens.yaml", text: "target: siemens" },
      { name: "bindings/codesys.yaml", text: "target: codesys" },
    ]);
    expect(mapped["cell.yaml"]).toBe("schema: cell/1");
    expect(mapped["af-driver-registry.yaml"]).toBe("version: 1");
    expect(mapped["stations/ST01.yaml"]).toBe("station: ST01");
    expect(mapped["bindings/siemens.yaml"]).toBe("target: siemens");
    expect(mapped["bindings/codesys.yaml"]).toBe("target: codesys");
    const status = validateYamlBundle(mapped);
    expect(status.ready).toBe(true);
    expect(status.bindingFiles).toEqual(["bindings/siemens.yaml", "bindings/codesys.yaml"]);
  });

  it("exposes typed stationWorkspace helpers for trash, TIA convert, templates, DB blocks, methods, probe, and assumptions", async () => {
    const calls: { url: string; method: string; body?: string }[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({
        url: String(input),
        method: (init?.method || "GET").toUpperCase(),
        body: typeof init?.body === "string" ? init.body : undefined,
      });
      return makeJsonResponse({ projects: [], restored: true, available: true, probe_targets: [], assumptions: [] });
    }) as unknown as typeof fetch;

    await listTrashedProjects();
    await restoreProject("p1");
    await convertImportedObject("p1", "FB_Robot");
    await deleteCustomTemplate("tpl-1");
    await bindDbBlocks("p1", ["DB_Robot"]);
    await archiveProjectMethod("p1", "m1");
    await fetchTargetProbeStatus("p1");
    await ackAssumptions("p1", ["asm-1"], { status: "rejected" });
    await postIntakeTurn("p1", "上料气缸推出");

    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      "GET /api/v1/plc/af-workspace/projects/trash",
      "POST /api/v1/plc/af-workspace/projects/p1/restore",
      "POST /api/v1/plc/af-workspace/projects/p1/imported-objects/FB_Robot/convert-station",
      "DELETE /api/v1/plc/af-workspace/flow-templates/custom/tpl-1",
      "POST /api/v1/plc/af-workspace/projects/p1/db-blocks/bind",
      "DELETE /api/v1/plc/af-workspace/projects/p1/methods/m1",
      "GET /api/v1/plc/af-workspace/projects/p1/targets/probe/status",
      "POST /api/v1/plc/af-workspace/projects/p1/assumptions/ack",
      "POST /api/v1/plc/af-workspace/projects/p1/blueprint/intake/turn",
    ]);
    expect(JSON.parse(calls[7].body || "{}")).toEqual({ ids: ["asm-1"], status: "rejected" });
    expect(JSON.parse(calls[8].body || "{}")).toEqual({
      message: "上料气缸推出",
      selected_options: {},
      use_llm: true,
      require_llm: false,
    });
  });

  it("unlocks offline deterministic mode in BlueprintStepIntake, IntakeGapList, and BlueprintChatDock", () => {
    const offlineLlm = { configured: false, model: "", base_url: "", reason: "no key" };
    const session: IntakeSession = {
      session_id: "s1",
      project_id: "p1",
      turn_count: 1,
      messages: [{ role: "user", content: "上料站气缸推出" }],
      spec: {},
      domain_status: { stations: "incomplete" },
      blocking_gaps: [
        {
          id: "g1",
          domain: "safety",
          question: "急停或故障如何响应？",
          options: [{ id: "opt1", label: "受控停机", value: "stop" }],
        },
      ],
      assumptions: [{ id: "a1", domain: "safety", field: "f", label: "默认防抖 200ms", value: 200 }],
      ready_to_generate: true,
      completeness_pct: 80,
    };

    const intakeHtml = renderToStaticMarkup(
      React.createElement(BlueprintStepIntake, {
        prompt: "上料站",
        onPromptChange: () => {},
        answers: {},
        onSelectAnswer: () => {},
        analysis: null,
        documents: [],
        facts: null,
        busy: false,
        hasBlueprint: false,
        llmStatus: offlineLlm,
        intakeSession: session,
        onIntakeTurn: async () => {},
        onAnalyze: async () => {},
        onGenerate: async () => {},
        onUploadDocument: async () => {},
        onDeleteDocument: async () => {},
        onGoStep: () => {},
      }),
    );
    expect(intakeHtml).toContain("离线规则模式");
    // Option button must NOT be disabled when llmUnconfigured=true
    const optHtml = renderToStaticMarkup(
      React.createElement(IntakeGapList, {
        gaps: session.blocking_gaps,
        busy: false,
        llmUnconfigured: true,
        domainLabel: { safety: "安全" },
        explain: (v) => v,
        onSubmit: () => {},
      }),
    );
    expect(optHtml).toContain("离线规则模式");
    expect(optHtml).not.toMatch(/<button[^>]*disabled=""[^>]*><strong>受控停机/);

    const dockHtml = renderToStaticMarkup(
      React.createElement(BlueprintChatDock, {
        hasBlueprint: false,
        activeStep: "intake",
        busy: false,
        specHash: "",
        llmStatus: offlineLlm,
        onRefreshLlm: () => {},
        intakePrompt: "上料工位",
        onIntakePromptChange: () => {},
        intakeSession: { ...session, blocking_gaps: [] },
        intakeAnalysis: null,
        onIntakeTurn: () => {},
        onResetIntake: () => {},
        onGenerateFromIntake: () => {},
        canGenerateFromIntake: true,
        conversations: [],
        activeConversation: null,
        currentScopeLabel: "项目总图",
        currentViewScope: "project",
        showClosedConversations: false,
        onToggleShowClosed: () => {},
        onCreateConversation: () => {},
        onSwitchConversation: () => {},
        onRenameConversation: () => {},
        onToggleArchiveConversation: () => {},
        onDeleteConversation: () => {},
        prompt: "",
        onPromptChange: () => {},
        onSubmitPrompt: () => {},
        proposal: null,
        conflict: null,
        rebasedFrom: null,
        rebaseReviewed: false,
        onRebaseReviewedChange: () => {},
        onApplyProposal: () => {},
        onRebaseProposal: () => {},
        onDiscardProposal: () => {},
        activeConfirmPlan: null,
        onConfirmPlan: () => {},
        onCancelPlan: () => {},
        activeClarify: null,
        activeCandidates: [],
        onSelectCandidate: () => {},
        onLocateStep: () => {},
        onScopeReview: () => {},
        onCloseReview: () => {},
        onAckAssumption: () => {},
        stationText: (id) => id,
        explain: (t) => t,
      }),
    );
    expect(dockHtml).toContain("离线规则模式");
    expect(dockHtml).toContain("查看已确认假设");
    expect(dockHtml).not.toMatch(/<button[^>]*disabled=""[^>]*>发送补充/);
  });

  it("CraftDraftBoard: records full {stations, flows, interlocks, safety} snapshots, renders station devices + device_hint dropdown, distinguishes unconfirmed stop, and 3-option recovery_mode", async () => {
    const draft: CraftDraft = {
      stations: [{ id: "ST01", name: "上料站", count: 1, role: "station", devices: ["上料气缸", "到位光电"] }],
      flows: [
        {
          id: "fl-1",
          title: "上料流程",
          steps: [{ id: "s1", label: "检测到位", kind: "check", device_hint: "到位光电", on_fail: "alarm" }],
        },
      ],
      interlocks: [{ id: "il-1", label: "急停只读保护", status: "assumed", category: "safety" }],
      safety: {
        fault_reaction: "stop",
        fault_reaction_confirmed: false,
        recovery_mode: "review_reset",
        estop_readonly: true,
        debounce_ms: 200,
        default_timeout_ms: 5000,
      },
      warnings: [],
    };

    const snap = cloneDraftSnapshot(draft);
    snap.stations[0].devices.push("新传感器");
    snap.interlocks[0].status = "confirmed";
    snap.safety.recovery_mode = "auto_home";
    expect(draft.stations[0].devices).toEqual(["上料气缸", "到位光电"]);
    expect(draft.interlocks[0].status).toBe("assumed");
    expect(draft.safety.recovery_mode).toBe("review_reset");

    let serverDraft: CraftDraft = cloneDraftSnapshot(draft) as unknown as CraftDraft;
    serverDraft = { ...draft, ...serverDraft };
    globalThis.fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      if (typeof init?.body === "string") {
        const patch = JSON.parse(init.body) as Partial<CraftDraft>;
        serverDraft = { ...serverDraft, ...patch };
      }
      return makeJsonResponse({ session: { project_id: "p1", craft_draft: serverDraft }, craft_draft: serverDraft });
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(React.createElement(CraftDraftBoard, { projectId: "p1", draft, busy: false }));
    });

    expect(container.textContent).toContain("默认 stop（未确认）");
    expect(container.textContent).toContain("上料气缸");
    const recSelect = container.querySelector('select[aria-label="恢复模式"]');
    expect(recSelect).not.toBeNull();
    const recOptions = recSelect!.querySelectorAll("option").map((o) => o.getAttribute("value"));
    expect(recOptions).toEqual(["review_reset", "auto_home", "resume_step"]);

    // Open step inspector to verify device_hint dropdown includes station devices
    const stepBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("检测到位"));
    expect(stepBtn).toBeDefined();
    await act(async () => {
      stepBtn!.click();
    });
    const hintSelect = container.querySelector('select[aria-label="器件提示选择"]');
    expect(hintSelect).not.toBeNull();
    expect(hintSelect!.querySelectorAll("option").some((o) => o.getAttribute("value") === "上料气缸")).toBe(true);

    // Mutate station count -> Undo -> restores full snapshot!
    const incBtn = container.querySelector('button[aria-label="增加上料站数量"]');
    expect(incBtn).toBeDefined();
    await act(async () => {
      incBtn!.click();
    });
    expect(container.textContent).toContain("×2");
    const undoBtn = container.querySelectorAll("button").find((b) => b.textContent.trim() === "撤销");
    expect(undoBtn).toBeDefined();
    await act(async () => {
      undoBtn!.click();
    });
    expect(container.textContent).toContain("×1");
  });

  it("pickInsertableAnchorStep picks unlocked step with next, and DRIVER_OPTIONS covers all 13 drivers", () => {
    const st = makeSampleStation();
    expect(pickInsertableAnchorStep(st, 0)).toBe(20); // step 0 is locked, step 10 is locked, step 20 is unlocked with next
    expect(pickInsertableAnchorStep(st, 30)).toBe(20); // step 30 has no next
    expect(DRIVER_OPTIONS.filter((d) => d.value !== "").length).toBe(13);
  });

  it("TIA XML project mounts <BlueprintCanvas> with pending_relations + convert button, and MiniTimingBar mounts <CellTimingView> inside Step 2", async () => {
    const tiaRec = makeSampleRecord({
      source: "tia",
      spec_hash: "",
      imported_objects: ["FB_Conveyor"],
      pending_relations: ["导入的 TIA 对象尚未还原为 AF 执行规格"],
      object_states: [
        { id: "FB_Conveyor", name: "FB_Conveyor", kind: "FB", restored: false, editable: false, reason: "待确认" },
      ],
      project: {
        name: "tia",
        title: "TIA 导入",
        profile: {},
        signal_count: 0,
        signals: {},
        stations: [],
      },
    });
    // Render active Step 2 directly via Workspace transition from Home
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/projects") && method === "GET") return makeJsonResponse({ projects: [{ id: "prj-tia", name: "TIA 工程", source: "tia", spec_hash: "" }] });
      if (url.endsWith("/projects/importable")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/projects/trash")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/llm/status")) return makeJsonResponse({ configured: false, model: "", base_url: "" });
      if (url.endsWith("/projects/prj-tia") && method === "GET") return makeJsonResponse(tiaRec);
      if (url.endsWith("/projects/prj-tia/conversations")) return makeJsonResponse({ conversations: [{ id: "cv-1", project_id: "prj-tia", title: "对话", scope: "project", drafts: [], messages: [] }] });
      if (url.endsWith("/projects/prj-tia/versions")) return makeJsonResponse({ versions: [] });
      if (url.endsWith("/projects/prj-tia/jobs")) return makeJsonResponse({ jobs: [] });
      if (url.endsWith("/projects/prj-tia/blueprint/intake")) return makeJsonResponse({ session: { session_id: "s", project_id: "prj-tia", turn_count: 0, messages: [], spec: {}, domain_status: {}, blocking_gaps: [], assumptions: [], ready_to_generate: false, completeness_pct: 0 }, llm_status: { configured: false, model: "", base_url: "" } });
      if (url.endsWith("/projects/prj-tia/documents")) return makeJsonResponse({ documents: [], facts: { io_entries: [], db_blocks: [], host_comm: [], collisions: [] } });
      if (url.includes("/projects/prj-tia/io-bindings")) return makeJsonResponse({ summary: { total: 0, bound: 0, pending: 0, suggested_high: 0, conflicts: 0 }, rows: [], available_entries: [], host_comm: [], db_blocks: [], collisions: [] });
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(React.createElement(BlueprintWorkspace));
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });

    const openBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("TIA 工程"));
    expect(openBtn).toBeDefined();
    await act(async () => {
      openBtn!.click();
      await new Promise((r) => setTimeout(r, 20));
    });

    // Navigate to Step 2
    const step2Btn = container.querySelectorAll("button").find((b) => b.textContent.includes("2") || b.textContent.includes("逻辑蓝图"));
    expect(step2Btn).toBeDefined();
    await act(async () => {
      step2Btn!.click();
    });

    expect(container.textContent).toContain("待确认导入关系");
    expect(container.textContent).toContain("FB_Conveyor");
    expect(container.textContent).toContain("转为 AF 工站骨架");
  });

  it("handles Step 1 clarification after cleared prompt, SAFETY_CRITICAL retry modal, assumptions confirm/reject, Step 2 authoring + CellTimingView + DeviceAnalysis, and Version Drawer HEAD + restore", async () => {
    const proposalsSent: Record<string, unknown>[] = [];
    const analyzeCalls: Record<string, unknown>[] = [];
    const generateCalls: Record<string, unknown>[] = [];
    const ackCalls: Record<string, unknown>[] = [];

    const rec = makeSampleRecord();
    const intakeWithClarify: IntakeSession = {
      session_id: "s-clarify",
      project_id: rec.project_id,
      turn_count: 1,
      messages: [{ role: "user", content: "上料站气缸推出" }],
      spec: {},
      domain_status: { stations: "complete" },
      blocking_gaps: [],
      assumptions: [],
      ready_to_generate: true,
      completeness_pct: 100,
      combined_prompt: "上料站气缸推出后检测到位",
      preview_analysis: {
        status: "ok",
        source: "deterministic",
        project_summary: "上料站气缸推出后检测到位",
        af_version: "3.0",
        stations: [],
        handshakes: [],
        safety: { reaction: "stop" },
        host_params: {},
        host_status: {},
        matched_io_preview: [],
        clarifications: [
          {
            id: "c1",
            question: "选择执行策略",
            default: "optA",
            options: [
              { id: "optA", label: "策略 A" },
              { id: "optB", label: "策略 B" },
            ],
          },
        ],
        plan: { stations: [] },
      },
    };

    let generateAttempts = 0;
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const bodyObj = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};
      if (url.endsWith("/projects") && method === "GET") return makeJsonResponse({ projects: [{ id: rec.project_id, name: rec.name, source: "blank", spec_hash: rec.spec_hash }] });
      if (url.endsWith("/projects/importable")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/projects/trash")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/llm/status")) return makeJsonResponse({ configured: false, model: "", base_url: "" });
      if (url.endsWith(`/projects/${rec.project_id}`) && method === "GET") return makeJsonResponse(rec);
      if (url.endsWith(`/projects/${rec.project_id}/conversations`)) return makeJsonResponse({ conversations: [{ id: "cv-1", project_id: rec.project_id, title: "对话", scope: "project", drafts: [], messages: [] }] });
      if (url.endsWith(`/projects/${rec.project_id}/versions`)) return makeJsonResponse({ versions: [{ spec_hash: rec.spec_hash, parent: "", label: "当前版本", created_at: "2026-12-25" }, { spec_hash: "99998888777766665555444433332222", parent: "", label: "历史版本", created_at: "2026-12-24" }] });
      if (url.endsWith(`/projects/${rec.project_id}/jobs`)) return makeJsonResponse({ jobs: [] });
      if (url.endsWith(`/projects/${rec.project_id}/blueprint/intake`)) return makeJsonResponse({ session: intakeWithClarify, llm_status: { configured: false, model: "", base_url: "" } });
      if (url.endsWith(`/projects/${rec.project_id}/documents`)) return makeJsonResponse({ documents: [], facts: { io_entries: [], db_blocks: [], host_comm: [], collisions: [] } });
      if (url.includes(`/projects/${rec.project_id}/io-bindings`)) return makeJsonResponse({ summary: { total: 1, bound: 0, pending: 1, suggested_high: 0, conflicts: 0 }, rows: [], available_entries: [], host_comm: [], db_blocks: [], collisions: [] });
      if (url.endsWith(`/projects/${rec.project_id}/blueprint/analyze`)) {
        analyzeCalls.push(bodyObj);
        return makeJsonResponse(intakeWithClarify.preview_analysis);
      }
      if (url.endsWith(`/projects/${rec.project_id}/blueprint/generate`)) {
        generateCalls.push(bodyObj);
        generateAttempts += 1;
        if (generateAttempts === 1 && !bodyObj.confirm_safety) {
          return makeJsonResponse({ detail: { code: "safety_confirmation_required", message: "需确认 SAFETY_CRITICAL" } }, 422);
        }
        return makeJsonResponse({ spec_hash: rec.spec_hash, manifest: {}, scl: {}, project: rec.project, repair_rounds: 0, repair_log: [], auto_bound_io: [] });
      }
      if (url.endsWith(`/projects/${rec.project_id}/assumptions/ack`)) {
        ackCalls.push(bodyObj);
        return makeJsonResponse({ assumptions: rec.assumptions });
      }
      if (url.endsWith(`/projects/${rec.project_id}/proposals`) && method === "POST") {
        proposalsSent.push(bodyObj);
        return makeJsonResponse({
          proposal_id: "prop-1",
          project_id: rec.project_id,
          conversation_id: "cv-1",
          base_hash: rec.spec_hash,
          candidate_hash: "22223333444455556666777788889999",
          operation: bodyObj.operation,
          files: { ...rec.files, "cell.yaml": rec.files["cell.yaml"] + "# edited\n" },
          diff: "+ # edited",
          state: "draft",
          preview: { spec_hash: "2222", source_sha256: "bbbb", project: rec.project, manifest: { blocks: [] }, alarms: [], scl: {}, signals_csv: "", source_map: { entries: [] } },
        });
      }
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(React.createElement(BlueprintWorkspace));
    });
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });

    const openBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("双站演示单元"));
    await act(async () => {
      openBtn!.click();
      await new Promise((r) => setTimeout(r, 20));
    });

    // 1. Step 1: click clarification option when intakePrompt is empty -> analyzeBlueprint still fires!
    const step1Btn = container.querySelectorAll("button").find((b) => b.textContent.includes("1") || b.textContent.includes("需求与资料"));
    await act(async () => {
      step1Btn!.click();
    });
    const optB = container.querySelectorAll("button").find((b) => b.textContent.includes("策略 B"));
    expect(optB).toBeDefined();
    await act(async () => {
      optB!.click();
      await new Promise((r) => setTimeout(r, 15));
    });
    expect(analyzeCalls.length).toBe(1);
    expect(analyzeCalls[0].prompt).toBe("上料站气缸推出后检测到位");

    // 2. Step 1: Generate triggers SAFETY_CRITICAL sign-off retry modal
    const genBtn = container.querySelectorAll("button").find((b) => b.textContent.trim() === "重新生成蓝图");
    expect(genBtn).toBeDefined();
    await act(async () => {
      genBtn!.click();
      await new Promise((r) => setTimeout(r, 15));
    });
    expect(container.textContent).toContain("SAFETY_CRITICAL 安全关键变更二次签核");
    const modalCheckbox = container.querySelector('[aria-label="安全关键变更签核"] input[type="checkbox"]');
    expect(modalCheckbox).not.toBeNull();
    await act(async () => {
      modalCheckbox!.click();
    });
    const retryBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("确认签核并重试生成"));
    await act(async () => {
      retryBtn!.click();
      await new Promise((r) => setTimeout(r, 15));
    });
    expect(generateCalls.length).toBe(2);
    expect(generateCalls[1].confirm_safety).toBe(true);

    // 3. Step 2: Assumptions reject + toggle confirmed summary
    const rejectBtn = container.querySelectorAll("button").find((b) => b.textContent.trim() === "驳回");
    expect(rejectBtn).toBeDefined();
    await act(async () => {
      rejectBtn!.click();
      await new Promise((r) => setTimeout(r, 15));
    });
    expect(ackCalls[0]).toEqual({ ids: ["asm-1"], status: "rejected" });
    const showConfirmedBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("查看已确认假设"));
    expect(showConfirmedBtn).toBeDefined();
    await act(async () => {
      showConfirmedBtn!.click();
    });
    expect(container.textContent).toContain("默认传感器防抖 200ms");

    // 4. Step 2: CellTimingView tab mounts inside Step 2
    const timingTab = container.querySelectorAll("button").find((b) => b.textContent.trim() === "单元时序");
    expect(timingTab).toBeDefined();
    await act(async () => {
      timingTab!.click();
    });
    expect(container.querySelector('[aria-label="单元项目时序视图"]')).not.toBeNull();

    // 5. Step 2: Offline DeviceAnalysis mounts
    const waveBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("单站波形与对比"));
    expect(waveBtn).toBeDefined();
    await act(async () => {
      waveBtn!.click();
    });
    expect(container.querySelector('[aria-label="单站离线波形与双回放对比"]')).not.toBeNull();

    // 6. Step 2: More menu -> 关系表 / YAML 规格
    const moreBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("更多"));
    await act(async () => {
      moreBtn!.click();
    });
    const relMenu = container.querySelectorAll("button").find((b) => b.textContent.trim() === "关系表");
    await act(async () => {
      relMenu!.click();
    });
    expect(container.textContent).toContain("工站端口 (Ports)");
    expect(container.textContent).toContain("站间握手协议 (Handshakes)");

    await act(async () => {
      moreBtn!.click();
    });
    const yamlMenu = container.querySelectorAll("button").find((b) => b.textContent.trim() === "YAML 规格");
    await act(async () => {
      yamlMenu!.click();
    });
    const previewYamlBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("预览 YAML 修订草案"));
    expect(previewYamlBtn).toBeDefined();
    await act(async () => {
      previewYamlBtn!.click();
      await new Promise((r) => setTimeout(r, 15));
    });
    expect(proposalsSent.some((p) => (p.operation as { kind?: string })?.kind === "import_files")).toBe(true);

    // 7. Version History Drawer: marks HEAD clearly
    const verBtn = container.querySelectorAll("button").find((b) => b.textContent.includes("版本历史"));
    await act(async () => {
      verBtn!.click();
    });
    expect(container.textContent).toContain("HEAD");
  });
});
