import { authHeaders } from "@/composables/useAuth";

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE" | "HEAD";

export type QueryParams = Record<string, string | number | boolean | null | undefined>;

export interface ApiRequestOptions {
  method?: HttpMethod | (string & {});
  query?: QueryParams;
  /** JSON-serializable body (mutually exclusive with `body`). */
  json?: unknown;
  /** Raw request body (FormData, Blob, ArrayBuffer, string, etc.). */
  body?: BodyInit | null;
  headers?: Record<string, string>;
  /** Attach authHeaders automatically (default true). Pass false for public or signed URLs. */
  auth?: boolean;
  /** Omit Content-Type header (automatically true for FormData bodies). */
  omitContentType?: boolean;
  credentials?: RequestCredentials;
  signal?: AbortSignal;
  cache?: RequestCache;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: unknown;
  readonly details?: Record<string, unknown>;
  readonly body: unknown;

  constructor(
    message: string,
    opts: {
      status: number;
      code?: string;
      detail?: unknown;
      details?: Record<string, unknown>;
      body?: unknown;
    },
  ) {
    super(message);
    this.name = "ApiError";
    this.status = opts.status;
    this.code = opts.code ?? defaultErrorCode(opts.status);
    this.detail = opts.detail;
    this.details = opts.details;
    this.body = opts.body;
  }
}

function defaultErrorCode(status: number): string {
  if (status === 401) return "unauthorized";
  if (status === 403) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 409) return "conflict";
  if (status === 429) return "rate_limited";
  if (status === 0) return "network_error";
  return "request_failed";
}

export function buildApiUrl(path: string, query?: QueryParams): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    params.set(key, String(value));
  }
  const qs = params.toString();
  if (!qs) return path;
  return path.includes("?") ? `${path}&${qs}` : `${path}?${qs}`;
}

export async function readResponseJson<T = unknown>(res: Response): Promise<T | null> {
  if (typeof res.json !== "function") return null;
  try {
    return (await res.json()) as T;
  } catch {
    return null;
  }
}

export function extractErrorMessage(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const rec = detail as { message?: unknown; code?: unknown };
    if (typeof rec.message === "string" && rec.message.trim()) return rec.message;
    if (typeof rec.code === "string" && rec.code.trim()) return rec.code;
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object" && "msg" in item) {
          const rec = item as { loc?: unknown; msg: unknown };
          const loc = Array.isArray(rec.loc) ? rec.loc.join(".") : "";
          return loc ? `${loc}: ${String(rec.msg)}` : String(rec.msg);
        }
        return null;
      })
      .filter((v): v is string => Boolean(v));
    if (parts.length) return parts.join("; ");
  }
  return fallback;
}

function hasHeader(headers: Record<string, string>, name: string): boolean {
  const needle = name.toLowerCase();
  return Object.keys(headers).some((k) => k.toLowerCase() === needle);
}

function mergeHeadersCaseInsensitive(
  base: Record<string, string>,
  overrides?: Record<string, string>,
): Record<string, string> {
  if (!overrides) return base;
  const out: Record<string, string> = { ...base };
  const lowerIndex = new Map<string, string>();
  for (const key of Object.keys(out)) {
    lowerIndex.set(key.toLowerCase(), key);
  }
  for (const [key, value] of Object.entries(overrides)) {
    const existing = lowerIndex.get(key.toLowerCase());
    if (existing && existing !== key) delete out[existing];
    out[key] = value;
    lowerIndex.set(key.toLowerCase(), key);
  }
  return out;
}

function buildHeaders(method: string, options: ApiRequestOptions): Record<string, string> | undefined {
  if (options.auth === false) {
    const out = options.headers ? { ...options.headers } : {};
    if (options.json !== undefined && !options.omitContentType && !hasHeader(out, "content-type")) {
      out["Content-Type"] = "application/json";
    }
    return Object.keys(out).length > 0 ? out : undefined;
  }
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  const omitContentType = Boolean(options.omitContentType || isFormData);
  const base: Record<string, string> =
    typeof authHeaders === "function" ? { ...authHeaders(method) } : {};

  if (omitContentType) {
    for (const key of Object.keys(base)) {
      if (key.toLowerCase() === "content-type") delete base[key];
    }
  }
  const merged = mergeHeadersCaseInsensitive(base, options.headers);
  if (options.json !== undefined && !omitContentType && !hasHeader(merged, "content-type")) {
    merged["Content-Type"] = "application/json";
  }
  return merged;
}

/**
 * Low-level unified HTTP entry point wrapping native `fetch`.
 * Keeps full compatibility with Vitest `globalThis.fetch` mocks and future OpenAPI clients.
 */
export function apiFetch(path: string, options: ApiRequestOptions = {}): Promise<Response> {
  const method = (options.method ?? "GET").toUpperCase();
  const url = buildApiUrl(path, options.query);
  const headers = buildHeaders(method, options);
  const init: RequestInit = {};

  if (options.method) init.method = options.method;
  if (headers) init.headers = headers;
  if (options.json !== undefined) {
    init.body = JSON.stringify(options.json);
  } else if (options.body !== undefined) {
    init.body = options.body;
  }
  if (options.credentials !== undefined) init.credentials = options.credentials;
  if (options.signal !== undefined) init.signal = options.signal;
  if (options.cache !== undefined) init.cache = options.cache;

  return Object.keys(init).length > 0 ? globalThis.fetch(url, init) : globalThis.fetch(url);
}

export async function toApiError(res: Response, fallback?: string): Promise<ApiError> {
  const status = typeof res.status === "number" ? res.status : 500;
  const body = await readResponseJson<Record<string, unknown>>(res);
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : body;
  const fallbackMsg = fallback || res.statusText || `HTTP ${status}`;
  const message = extractErrorMessage(detail, fallbackMsg);
  const code =
    detail && typeof detail === "object" && !Array.isArray(detail) && typeof (detail as { code?: unknown }).code === "string"
      ? String((detail as { code: string }).code)
      : defaultErrorCode(status);
  const details =
    detail && typeof detail === "object" && !Array.isArray(detail) && typeof (detail as { details?: unknown }).details === "object"
      ? ((detail as { details?: Record<string, unknown> }).details ?? undefined)
      : undefined;
  return new ApiError(message, { status, code, detail, details, body });
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const res = await apiFetch(path, options);
  if (!res.ok) {
    throw await toApiError(res);
  }
  if (res.status === 204) return undefined as T;
  const data = await readResponseJson<T>(res);
  return (data ?? ({} as T)) as T;
}

export function apiGet<T>(
  path: string,
  options: Omit<ApiRequestOptions, "method" | "json" | "body"> = {},
): Promise<T> {
  return apiRequest<T>(path, options);
}

export function apiPost<T>(
  path: string,
  json?: unknown,
  options: Omit<ApiRequestOptions, "method" | "json"> = {},
): Promise<T> {
  return apiRequest<T>(path, { ...options, method: "POST", json });
}

export function apiPut<T>(
  path: string,
  json?: unknown,
  options: Omit<ApiRequestOptions, "method" | "json"> = {},
): Promise<T> {
  return apiRequest<T>(path, { ...options, method: "PUT", json });
}

export function apiPatch<T>(
  path: string,
  json?: unknown,
  options: Omit<ApiRequestOptions, "method" | "json"> = {},
): Promise<T> {
  return apiRequest<T>(path, { ...options, method: "PATCH", json });
}

export function apiDelete<T = void>(
  path: string,
  options: Omit<ApiRequestOptions, "method"> = {},
): Promise<T> {
  return apiRequest<T>(path, { ...options, method: "DELETE" });
}
