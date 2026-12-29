import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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
      tokens.forEach((t) => t && this.set.delete(t));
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
    _value = "";
    _checked = false;
    _selected = false;
    defaultSelected = false;
    disabled = false;
    multiple = false;
    type = "";
    name = "";
    scrollTop = 0;
    scrollHeight = 0;
    oninput: unknown = null;
    onchange: unknown = null;
    onclick: unknown = null;
    onkeydown: unknown = null;
    onkeyup: unknown = null;
    onsubmit: unknown = null;
    onfocus: unknown = null;
    onblur: unknown = null;
    private _innerHTML = "";
    constructor(tagName: string, doc: FakeDocument | null, ns = "http://www.w3.org/1999/xhtml") {
      super(1, tagName.toUpperCase(), doc);
      this.tagName = tagName.toUpperCase();
      this.namespaceURI = ns;
      this.classList = new FakeClassList(() => {
        this.attributes.set("class", this.classList.toString());
      });
    }
    get value() {
      return this._value;
    }
    set value(v: string) {
      this._value = String(v ?? "");
    }
    get checked() {
      return this._checked;
    }
    set checked(v: boolean) {
      this._checked = Boolean(v);
    }
    get selected() {
      return this._selected;
    }
    set selected(v: boolean) {
      this._selected = Boolean(v);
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
      return this.childNodes
        .map((c) => ("textContent" in c ? (c as { textContent: string }).textContent : ""))
        .join("");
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
      if (k === "value") this._value = String(v);
      if (k === "type") this.type = String(v);
      if (k === "checked") this._checked = v !== "false";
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

  class FakeHTMLInputElement extends FakeElement {
    get value() {
      return this._value;
    }
    set value(v: string) {
      this._value = String(v ?? "");
    }
    get checked() {
      return this._checked;
    }
    set checked(v: boolean) {
      this._checked = Boolean(v);
    }
    get selected() {
      return this._selected;
    }
    set selected(v: boolean) {
      this._selected = Boolean(v);
    }
  }
  class FakeHTMLTextAreaElement extends FakeElement {}
  class FakeHTMLOptionElement extends FakeElement {
    get selected() {
      return this._selected;
    }
    set selected(v: boolean) {
      const next = Boolean(v);
      this._selected = next;
      if (next && this.parentNode instanceof FakeHTMLSelectElement && !this.parentNode.multiple) {
        for (const opt of this.parentNode.options) {
          if (opt !== this) opt._selected = false;
        }
      }
    }
  }
  class FakeHTMLSelectElement extends FakeElement {
    get value() {
      const sel = this.options.find((o) => o.selected) || this.options.find((o) => o.defaultSelected);
      if (sel) return sel.value || sel.getAttribute("value") || "";
      return this._value;
    }
    set value(v: string) {
      this._value = String(v ?? "");
      for (const opt of this.options) {
        const ov = opt.value || opt.getAttribute("value") || "";
        opt.selected = ov === this._value;
      }
    }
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
  class FakeHTMLIFrameElement extends FakeElement {}
  class FakeHTMLDivElement extends FakeElement {}
  class FakeHTMLSpanElement extends FakeElement {}
  class FakeHTMLAnchorElement extends FakeElement {}

  class FakeDocument extends FakeNode {
    body: FakeElement;
    documentElement: FakeElement;
    head: FakeElement;
    activeElement: FakeNode | null = null;
    defaultView: unknown = null;
    oninput: unknown = null;
    onchange: unknown = null;
    onclick: unknown = null;
    onkeydown: unknown = null;
    onkeyup: unknown = null;
    onsubmit: unknown = null;
    onfocus: unknown = null;
    onblur: unknown = null;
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
          get(target, prop) {
            if (typeof prop === "string" && /^\d+$/.test(prop)) {
              return target.options[Number(prop)];
            }
            const val = Reflect.get(target, prop, target);
            return typeof val === "function" ? val.bind(target) : val;
          },
          set(target, prop, value) {
            return Reflect.set(target, prop, value, target);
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

  return { doc, win, FakeElement, FakeEvent, FakeHTMLInputElement, FakeHTMLSelectElement };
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
import { BlueprintWorkspace } from "../shell/BlueprintWorkspace";
import { LlmProviderModal } from "../shell/LlmProviderModal";
import {
  BUILTIN_LLM_PRESETS,
  activateLlmProvider,
  createLlmProvider,
  deleteLlmProvider,
  discoverLlmModels,
  fetchLlmPresets,
  fetchLlmProvidersSnapshot,
  normalizeRoleBindings,
  testLlmProvider,
  updateLlmProvider,
  type LlmProvider,
} from "../state/llmProviders";

function makeJsonResponse(data: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(status >= 200 && status < 300 ? { ok: true, data } : data),
  } as unknown as Response;
}

function setControlledInputValue(input: InstanceType<typeof domState.FakeElement>, value: string) {
  const protoSetter = Object.getOwnPropertyDescriptor(domState.FakeHTMLInputElement.prototype, "value")?.set;
  if (protoSetter) protoSetter.call(input, value);
  else input.value = value;
  input.dispatchEvent(new domState.FakeEvent("input", { bubbles: true }));
  input.dispatchEvent(new domState.FakeEvent("change", { bubbles: true }));
}

function makeSampleProviders(): LlmProvider[] {
  return [
    {
      id: "prov-deepseek",
      name: "DeepSeek 主力",
      preset_id: "deepseek",
      protocol: "openai_compatible",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      secret_mode: "keychain",
      api_key_env: "",
      allow_lan: false,
      is_active: true,
      role_bindings: ["default", "reasoning"],
      has_secret: true,
      masked_key: "sk-****9999",
      discovered_models: ["deepseek-chat", "deepseek-reasoner"],
    },
    {
      id: "prov-ollama",
      name: "本机 Ollama",
      preset_id: "ollama",
      protocol: "ollama",
      base_url: "http://127.0.0.1:11434",
      model: "qwen2.5:14b",
      secret_mode: "none",
      api_key_env: "",
      allow_lan: false,
      is_active: false,
      role_bindings: ["fast"],
      has_secret: false,
      masked_key: "",
      discovered_models: ["qwen2.5:14b"],
    },
  ];
}

describe("LlmProviders state helpers & LlmProviderModal", () => {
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

  it("talks to frozen /api/v1/plc/llm/* endpoints and normalizes role_bindings", async () => {
    const calls: { url: string; method: string; body?: string }[] = [];
    const sample = makeSampleProviders()[0];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      calls.push({ url, method, body: typeof init?.body === "string" ? init.body : undefined });
      if (url.endsWith("/presets")) return makeJsonResponse({ presets: BUILTIN_LLM_PRESETS });
      if (url.endsWith("/providers") && method === "GET") {
        return makeJsonResponse({
          providers: [{ ...sample, role_bindings: undefined }],
          active_provider_id: sample.id,
          role_bindings: { default: sample.id, fast: sample.id },
        });
      }
      if (url.endsWith("/discover-models")) return makeJsonResponse({ models: ["deepseek-chat", "deepseek-reasoner"] });
      if (url.endsWith("/test")) {
        return makeJsonResponse({ ok: true, reachable: true, latency_ms: 95, model: "deepseek-chat", protocol: "openai_compatible", json_mode_ok: true, message: "OK" });
      }
      return makeJsonResponse({ provider: sample, deleted: sample.id });
    }) as unknown as typeof fetch;

    expect(normalizeRoleBindings(["default", "fast", "invalid" as never])).toEqual(["default", "fast"]);
    expect(normalizeRoleBindings({ default: "p1", fast: "p2", reasoning: "p1" }, "p1")).toEqual(["default", "reasoning"]);

    const presets = await fetchLlmPresets();
    expect(presets).toHaveLength(9);

    const snap = await fetchLlmProvidersSnapshot();
    expect(snap.active_provider_id).toBe(sample.id);
    expect(snap.providers[0].role_bindings).toEqual(["default", "fast"]);

    await createLlmProvider({
      name: "DeepSeek",
      preset_id: "deepseek",
      protocol: "openai_compatible",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      secret_mode: "keychain",
      api_key: "sk-test-1234",
      allow_lan: false,
      role_bindings: ["default"],
    });
    await updateLlmProvider("prov-deepseek", { model: "deepseek-reasoner" });
    await activateLlmProvider("prov-deepseek", ["default", "reasoning"]);
    const disc = await discoverLlmModels({
      protocol: "openai_compatible",
      base_url: "https://api.deepseek.com/v1",
      secret_mode: "keychain",
      allow_lan: false,
    });
    expect(disc.models).toEqual(["deepseek-chat", "deepseek-reasoner"]);
    const testRes = await testLlmProvider({
      protocol: "openai_compatible",
      base_url: "https://api.deepseek.com/v1",
      model: "deepseek-chat",
      secret_mode: "keychain",
      allow_lan: false,
    });
    expect(testRes.latency_ms).toBe(95);
    expect(testRes.json_mode_ok).toBe(true);
    await deleteLlmProvider("prov-deepseek");

    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      "GET /api/v1/plc/llm/presets",
      "GET /api/v1/plc/llm/providers",
      "POST /api/v1/plc/llm/providers",
      "PUT /api/v1/plc/llm/providers/prov-deepseek",
      "POST /api/v1/plc/llm/providers/prov-deepseek/activate",
      "POST /api/v1/plc/llm/providers/discover-models",
      "POST /api/v1/plc/llm/providers/test",
      "DELETE /api/v1/plc/llm/providers/prov-deepseek",
    ]);
  });

  it("renders all 9 presets, auto-fills protocol/base URL/model, discovers/tests/saves/activates without leaking raw secret", async () => {
    const rawSecret = "sk-super-secret-value-9999";
    let providers: LlmProvider[] = [];
    let activeId: string | null = null;
    const statusUpdatedCalls: { configured: boolean; model: string }[] = [];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};

      if (url.endsWith("/api/v1/plc/llm/presets")) {
        return makeJsonResponse({ presets: BUILTIN_LLM_PRESETS });
      }
      if (url.endsWith("/api/v1/plc/llm/providers") && method === "GET") {
        return makeJsonResponse({ providers, active_provider_id: activeId });
      }
      if (url.endsWith("/api/v1/plc/llm/providers/discover-models")) {
        return makeJsonResponse({ models: ["deepseek-chat", "deepseek-reasoner"] });
      }
      if (url.endsWith("/api/v1/plc/llm/providers/test")) {
        if (String(body.base_url || "").includes("169.254.169.254")) {
          return makeJsonResponse({ detail: "SSRF 防护已拦截元数据地址 169.254.169.254" }, 400);
        }
        return makeJsonResponse({
          ok: true,
          reachable: true,
          latency_ms: 128,
          model: String(body.model || "deepseek-chat"),
          protocol: String(body.protocol || "openai_compatible"),
          json_mode_ok: true,
          json_mode_detail: "返回合法 JSON 对象",
          message: "模型连接正常",
        });
      }
      if (url.endsWith("/api/v1/plc/llm/providers") && method === "POST") {
        expect(body.api_key).toBe(rawSecret);
        const created: LlmProvider = {
          id: "prov-created-1",
          name: String(body.name || "DeepSeek"),
          preset_id: String(body.preset_id || "deepseek"),
          protocol: (body.protocol as LlmProvider["protocol"]) || "openai_compatible",
          base_url: String(body.base_url || ""),
          model: String(body.model || ""),
          secret_mode: (body.secret_mode as LlmProvider["secret_mode"]) || "keychain",
          api_key_env: String(body.api_key_env || ""),
          allow_lan: Boolean(body.allow_lan),
          is_active: Boolean(body.is_active),
          role_bindings: (body.role_bindings as LlmProvider["role_bindings"]) || ["default"],
          has_secret: true,
          masked_key: "sk-****9999",
          discovered_models: (body.discovered_models as string[]) || [],
        };
        providers = [created];
        if (created.is_active) activeId = created.id;
        return makeJsonResponse({ provider: created });
      }
      if (url.endsWith("/api/v1/plc/af-workspace/llm/status")) {
        const active = providers.find((p) => p.is_active);
        return makeJsonResponse({
          configured: Boolean(active),
          model: active?.model || "",
          base_url: active?.base_url || "",
          provider_id: active?.id || null,
          provider_name: active?.name || null,
          has_secret: active?.has_secret || false,
          masked_key: active?.masked_key || "",
        });
      }
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(
        React.createElement(LlmProviderModal, {
          open: true,
          onClose: () => {},
          llmStatus: { configured: false, model: "", base_url: "" },
          onStatusUpdated: (st) => {
            if (st) statusUpdatedCalls.push({ configured: st.configured, model: st.model });
          },
        }),
      );
      await new Promise((r) => setTimeout(r, 20));
    });

    // Verify all 9 presets rendered
    const presetButtons = container.querySelectorAll("[data-preset-id]");
    expect(presetButtons).toHaveLength(9);
    for (const expectedName of [
      "DeepSeek",
      "OpenAI",
      "Anthropic Claude",
      "Google Gemini",
      "Qwen",
      "SiliconFlow",
      "Ollama (keyless)",
      "vLLM/LM Studio",
      "Custom OpenAI Compatible",
    ]) {
      expect(container.textContent).toContain(expectedName);
    }

    // Select Anthropic Claude -> verify protocol/base URL/model auto-fill
    const claudeBtn = container.querySelector('[data-preset-id="anthropic"]');
    expect(claudeBtn).not.toBeNull();
    await act(async () => {
      claudeBtn!.click();
    });
    const protocolSelect = container.querySelector('select[aria-label="协议类型"]');
    const urlInput = container.querySelector('input[aria-label="接口地址"]');
    const modelInput = container.querySelector('input[aria-label="模型名称"]');
    const allowLanCheckbox = container.querySelector('input[aria-label="允许访问局域网内网地址"]');
    expect(protocolSelect?.value).toBe("anthropic");
    expect(urlInput?.value).toBe("https://api.anthropic.com");
    expect(modelInput?.value).toBe("claude-3-7-sonnet-latest");
    expect(allowLanCheckbox?.checked).toBe(false);

    // Select Ollama (keyless) -> switches to ollama + none secret mode
    const ollamaBtn = container.querySelector('[data-preset-id="ollama"]');
    await act(async () => {
      ollamaBtn!.click();
    });
    expect(protocolSelect?.value).toBe("ollama");
    expect(urlInput?.value).toBe("http://127.0.0.1:11434");
    expect(modelInput?.value).toBe("qwen2.5:14b");
    expect(container.textContent).toContain("免密钥模式（Keyless）");

    // Switch back to DeepSeek, test SSRF error display first
    const deepseekBtn = container.querySelector('[data-preset-id="deepseek"]');
    await act(async () => {
      deepseekBtn!.click();
    });
    await act(async () => {
      setControlledInputValue(urlInput!, "http://169.254.169.254/latest/meta-data");
    });
    const testBtn = container.querySelectorAll("button").find((b) => b.textContent.trim() === "测试连接");
    expect(testBtn).toBeDefined();
    await act(async () => {
      testBtn!.click();
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(container.textContent).toContain("SSRF 防护已拦截元数据地址");

    // Restore DeepSeek URL, enter secret, discover models, click chip, test connection, save & activate
    await act(async () => {
      setControlledInputValue(urlInput!, "https://api.deepseek.com/v1");
    });
    const keyInput = container.querySelector('input[aria-label="API Key"]');
    expect(keyInput).not.toBeNull();
    await act(async () => {
      setControlledInputValue(keyInput!, rawSecret);
    });

    const discoverBtn = container.querySelectorAll("button").find((b) => b.textContent.trim() === "拉取模型");
    expect(discoverBtn).toBeDefined();
    await act(async () => {
      discoverBtn!.click();
      await new Promise((r) => setTimeout(r, 20));
    });
    const reasonerChip = container
      .querySelectorAll("button")
      .find((b) => b.textContent.trim() === "deepseek-reasoner");
    expect(reasonerChip).toBeDefined();
    await act(async () => {
      reasonerChip!.click();
    });
    expect(modelInput?.value).toBe("deepseek-reasoner");

    await act(async () => {
      testBtn!.click();
      await new Promise((r) => setTimeout(r, 20));
    });
    expect(container.textContent).toContain("延迟 128 ms");
    expect(container.textContent).toContain("JSON 模式正常");

    const saveActivateBtn = container
      .querySelectorAll("button")
      .find((b) => b.textContent.trim() === "保存并启用");
    expect(saveActivateBtn).toBeDefined();
    await act(async () => {
      saveActivateBtn!.click();
      await new Promise((r) => setTimeout(r, 30));
    });

    // Saved provider appears with masked_key, password input is cleared, and raw secret NEVER leaks in DOM
    expect(container.textContent).toContain("sk-****9999");
    expect(container.textContent).toContain("当前启用");
    expect(container.querySelector('[data-testid="editing-masked-key"]')?.textContent).toContain("sk-****9999");
    expect(container.querySelector('input[aria-label="API Key"]')?.value).toBe("");
    expect(container.textContent).not.toContain(rawSecret);
    expect(statusUpdatedCalls.at(-1)).toEqual({ configured: true, model: "deepseek-reasoner" });
  });

  it("renders masked_key without prefilling password input on edit, and supports activating/deleting saved providers", async () => {
    let providers = makeSampleProviders();
    const rawSecret = "sk-never-render-plaintext-7777";

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/api/v1/plc/llm/presets")) return makeJsonResponse({ presets: BUILTIN_LLM_PRESETS });
      if (url.endsWith("/api/v1/plc/llm/providers") && method === "GET") {
        return makeJsonResponse({
          providers,
          active_provider_id: providers.find((p) => p.is_active)?.id || null,
        });
      }
      if (url.endsWith("/api/v1/plc/llm/providers/prov-ollama/activate") && method === "POST") {
        providers = providers.map((p) => ({ ...p, is_active: p.id === "prov-ollama" }));
        return makeJsonResponse({ provider: providers[1] });
      }
      if (url.endsWith("/api/v1/plc/llm/providers/prov-deepseek") && method === "DELETE") {
        providers = providers.filter((p) => p.id !== "prov-deepseek");
        return makeJsonResponse({ deleted: "prov-deepseek" });
      }
      if (url.endsWith("/api/v1/plc/af-workspace/llm/status")) {
        const active = providers.find((p) => p.is_active);
        return makeJsonResponse({
          configured: Boolean(active),
          model: active?.model || "",
          base_url: active?.base_url || "",
          provider_id: active?.id || null,
          provider_name: active?.name || null,
        });
      }
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(
        React.createElement(LlmProviderModal, {
          open: true,
          onClose: () => {},
          llmStatus: { configured: true, model: "deepseek-chat", base_url: "https://api.deepseek.com/v1" },
        }),
      );
      await new Promise((r) => setTimeout(r, 20));
    });

    // Masked key shown on card + edit banner; password input remains empty
    expect(container.querySelector('[data-testid="provider-key-badge-prov-deepseek"]')?.textContent).toBe("sk-****9999");
    expect(container.querySelector('[data-testid="provider-key-badge-prov-ollama"]')?.textContent).toBe("免密钥 (Keyless)");
    expect(container.querySelector('input[aria-label="API Key"]')?.value).toBe("");
    expect(container.textContent).not.toContain(rawSecret);

    // Activate Ollama
    const activateBtn = container
      .querySelectorAll("button")
      .find((b) => b.textContent.trim() === "设为启用");
    expect(activateBtn).toBeDefined();
    await act(async () => {
      activateBtn!.click();
      await new Promise((r) => setTimeout(r, 25));
    });
    expect(container.textContent).toContain("已切换当前启用模型为「本机 Ollama · qwen2.5:14b」");

    // Delete DeepSeek provider
    const deleteBtns = container
      .querySelectorAll("button")
      .filter((b) => b.textContent.trim() === "删除");
    expect(deleteBtns.length).toBeGreaterThan(0);
    await act(async () => {
      deleteBtns[0].click();
      await new Promise((r) => setTimeout(r, 25));
    });
    const savedList = container.querySelector('[aria-label="已保存模型配置列表"]');
    expect(savedList).not.toBeNull();
    expect(savedList!.textContent).not.toContain("DeepSeek 主力");
    expect(savedList!.textContent).toContain("本机 Ollama");
  });

  it("BlueprintWorkspace top-bar LLM Status Pill opens LlmProviderModal and refreshes status on save/activate", async () => {
    const consoleErrors: string[] = [];
    const origError = console.error;
    vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      consoleErrors.push(args.map((a) => String(a)).join(" "));
      origError(...args);
    });

    let providers: LlmProvider[] = [
      {
        id: "prov-ollama",
        name: "本地 Ollama",
        preset_id: "ollama",
        protocol: "ollama",
        base_url: "http://127.0.0.1:11434",
        model: "qwen2.5:14b",
        secret_mode: "none",
        api_key_env: "",
        allow_lan: false,
        is_active: false,
        role_bindings: ["default"],
        has_secret: false,
        masked_key: "",
        discovered_models: ["qwen2.5:14b"],
      },
    ];

    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      if (url.endsWith("/projects") && method === "GET") return makeJsonResponse({ projects: [] });
      if (url.endsWith("/projects/importable")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/projects/trash")) return makeJsonResponse({ projects: [] });
      if (url.endsWith("/api/v1/plc/af-workspace/llm/status")) {
        const active = providers.find((p) => p.is_active);
        return makeJsonResponse({
          configured: Boolean(active),
          model: active?.model || "",
          base_url: active?.base_url || "",
          provider_id: active?.id || null,
          provider_name: active?.name || null,
          reason: active ? "" : "未配置外部 LLM",
        });
      }
      if (url.endsWith("/api/v1/plc/llm/presets")) return makeJsonResponse({ presets: BUILTIN_LLM_PRESETS });
      if (url.endsWith("/api/v1/plc/llm/providers") && method === "GET") {
        return makeJsonResponse({
          providers,
          active_provider_id: providers.find((p) => p.is_active)?.id || null,
        });
      }
      if (url.endsWith("/api/v1/plc/llm/providers/prov-ollama/activate") && method === "POST") {
        providers = providers.map((p) => ({ ...p, is_active: p.id === "prov-ollama" }));
        return makeJsonResponse({ provider: providers[0] });
      }
      return makeJsonResponse({});
    }) as unknown as typeof fetch;

    const container = domState.doc.createElement("div");
    domState.doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);
    roots.push(root);

    await act(async () => {
      root.render(React.createElement(BlueprintWorkspace));
      await new Promise((r) => setTimeout(r, 25));
    });

    const pill = container.querySelector('[data-testid="llm-status-pill"]');
    expect(pill).not.toBeNull();
    expect(pill!.textContent).toContain("未配置 LLM (离线规则模式)");

    await act(async () => {
      pill!.click();
      await new Promise((r) => setTimeout(r, 25));
    });

    const dialog = container.querySelector('[role="dialog"][aria-label="LLM 模型与服务配置"]');
    expect(dialog).not.toBeNull();

    const activateBtn = dialog!
      .querySelectorAll("button")
      .find((b) => b.textContent.trim() === "设为启用");
    expect(activateBtn).toBeDefined();
    await act(async () => {
      activateBtn!.click();
      await new Promise((r) => setTimeout(r, 30));
    });

    expect(pill!.textContent).toContain("AI · 本地 Ollama · qwen2.5:14b");
    expect(consoleErrors.some((msg) => /Rendered more hooks|Rendered fewer hooks|Rules of Hooks/i.test(msg))).toBe(false);
  });
});
