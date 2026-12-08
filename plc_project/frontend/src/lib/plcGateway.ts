/**
 * PLC gateway client — the only module in this repo that talks to
 * `gateway.app.main:app` (`/api/v1/plc/*`).
 *
 * Three cross-cutting capabilities that hand-written `fetch` keeps getting wrong:
 *   1. one base URL (env-driven, same-origin in dev via the Vite proxy);
 *   2. one error path — `GatewayError` carrying HTTP status + gateway code,
 *      with a graceful fallback when the body is not JSON;
 *   3. `{ ok, data }` envelope unwrapping in one place.
 */

const rawGateway = import.meta.env.VITE_GATEWAY_URL as string | undefined;

/**
 * Gateway base URL.
 * - Dev / Docker nginx: empty → same-origin `/api` (Vite or nginx proxy).
 * - Explicit VITE_GATEWAY_URL (including "") wins; only fall back to localhost
 *   when the env var is truly unset at build time.
 */
export const GATEWAY_BASE =
  rawGateway === undefined
    ? import.meta.env.DEV
      ? ""
      : "http://localhost:8000"
    : String(rawGateway).replace(/\/$/, "");

/** Any non-2xx / `ok:false` gateway answer, with the gateway code preserved. */
export class GatewayError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly body: unknown;

  constructor(
    message: string,
    options: { status: number; code?: string | null; body?: unknown },
  ) {
    super(message);
    this.name = "GatewayError";
    this.status = options.status;
    this.code = options.code ?? null;
    this.body = options.body;
  }
}

type GatewayErrorBody = {
  code?: string;
  message?: string;
  detail?: string;
};

/**
 * Gateway answers carry the error either as FastAPI's `detail`
 * (HTTPException) or as the `ApiResponse.error` envelope. Extract both.
 */
function failureFromBody(body: unknown, status: number): { code: string | null; message: string } {
  const raw =
    (body as { detail?: unknown } | null | undefined)?.detail ??
    (body as { error?: unknown } | null | undefined)?.error ??
    null;

  if (typeof raw === "string" && raw.trim()) {
    return { code: null, message: raw.trim() };
  }
  if (raw && typeof raw === "object") {
    const detail = raw as GatewayErrorBody;
    // Nested detail: { code, message } | { message } | { detail }
    const message =
      (typeof detail.message === "string" && detail.message.trim()) ||
      (typeof detail.detail === "string" && detail.detail.trim()) ||
      "";
    if (message) {
      return { code: detail.code ?? null, message };
    }
  }
  return { code: null, message: `网关请求失败（HTTP ${status}）` };
}

/**
 * Single fetch entrypoint: JSON in, `{ ok, data }` unwrapped, `GatewayError`
 * out. Falls back to the raw body text when the response is not JSON at all
 * (proxy HTML error pages, nginx 502, empty body).
 */
export async function requestPlc<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${GATEWAY_BASE}${path}`, {
    ...init,
    headers: { Accept: "application/json", ...(init?.headers ?? {}) },
  });
  const text = await res.text();
  let body: unknown = null;
  if (text) {
    try {
      body = JSON.parse(text) as unknown;
    } catch {
      body = text; // non-JSON body: keep it for the error message
    }
  }

  if (!res.ok) {
    const parsed = typeof body === "object" ? body : null;
    const { code, message } = failureFromBody(parsed, res.status);
    throw new GatewayError(
      typeof body === "string" && body.trim() ? body.trim() : message,
      { status: res.status, code, body },
    );
  }

  if (body && typeof body === "object" && (body as { ok?: boolean }).ok === false) {
    const { code, message } = failureFromBody(body, res.status);
    throw new GatewayError(message, { status: res.status, code, body });
  }

  const envelope = body as { data?: T } | null;
  return (envelope && "data" in envelope && envelope.data !== undefined
    ? envelope.data
    : body) as T;
}
