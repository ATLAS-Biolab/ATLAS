import { apiFetch } from "@/api/client";
import type { ComposerContext } from "@/composables/useComposerContext";
import type { PermissionRemember } from "@/types/message";
import type { QueuedMessageItem, SessionThinkingPayload } from "@/types/stream";

export const MAX_QUEUED_MESSAGES = 3;

export interface CommandErrorResult {
  ok: false;
  status: number;
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface CommandSuccessResult<T = Record<string, unknown>> {
  ok: true;
  status: number;
  data: T;
}

export type CommandResult<T = Record<string, unknown>> =
  | CommandSuccessResult<T>
  | CommandErrorResult;

export interface TurnAttachmentPayload {
  path: string;
  name?: string;
  mime_type?: string;
  size?: number;
}

export interface SubmitTurnInput {
  content: string;
  message_id?: string;
  project_id?: string | null;
  language?: string;
  input_origin?: "composer" | "ui";
  selection?: string;
  thinking_enabled?: boolean;
  thinking_effort?: string;
  attachments?: TurnAttachmentPayload[];
  composer_context?: ComposerContext;
}

export interface SessionPreferencesInput {
  project_id?: string | null;
  language?: string;
  selection?: string;
  thinking_enabled?: boolean;
  thinking_effort?: string;
}

export interface SessionPreferencesResponse {
  language?: string | null;
  selection?: string | null;
  thinking_payload?: SessionThinkingPayload | null;
}

async function parseError(res: Response): Promise<CommandErrorResult> {
  const body = (await res.json().catch(() => null)) as
    | { detail?: string | { code?: string; message?: string; details?: Record<string, unknown> } }
    | null;
  const detail = body?.detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    return {
      ok: false,
      status: res.status,
      code: String(detail.code || "request_failed"),
      message: String(detail.message || res.statusText || "Request failed"),
      details: detail.details,
    };
  }
  return {
    ok: false,
    status: res.status,
    code: res.status === 401 ? "unauthorized" : res.status === 403 ? "forbidden" : "request_failed",
    message: typeof detail === "string" && detail ? detail : res.statusText || "Request failed",
  };
}

async function sendCommand<T = Record<string, unknown>>(
  url: string,
  method: "POST" | "PATCH" | "DELETE",
  body?: Record<string, unknown>,
): Promise<CommandResult<T>> {
  try {
    const res = await apiFetch(url, {
      method,
      credentials: "same-origin",
      ...(body !== undefined ? { json: body } : {}),
    });
    if (!res.ok) return await parseError(res);
    const data = (await res.json().catch(() => ({}))) as T;
    return { ok: true, status: res.status, data };
  } catch (exc) {
    return {
      ok: false,
      status: 0,
      code: "network_error",
      message: exc instanceof Error ? exc.message : "Network error",
    };
  }
}

function buildTurnBody(input: SubmitTurnInput): Record<string, unknown> {
  const body: Record<string, unknown> = { content: input.content };
  if (input.message_id) body.message_id = input.message_id;
  if (input.project_id) body.project_id = input.project_id;
  if (input.language) body.language = input.language;
  if (input.input_origin) body.input_origin = input.input_origin;
  if (input.selection) body.selection = input.selection;
  if (input.thinking_enabled !== undefined) body.thinking_enabled = input.thinking_enabled;
  if (input.thinking_effort) body.thinking_effort = input.thinking_effort;
  if (input.attachments?.length) body.attachments = input.attachments;
  if (input.composer_context) body.composer_context = input.composer_context;
  return body;
}

export function submitSessionTurn(
  sessionId: string,
  input: SubmitTurnInput,
): Promise<CommandResult<{ status: string; session_id: string; message_id: string }>> {
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/turns`,
    "POST",
    buildTurnBody(input),
  );
}

export type EnqueueMessageResponse =
  | { status: "dispatched"; session_id: string; message_id: string }
  | { status: "queued"; session_id: string; item: QueuedMessageItem };

export function enqueueSessionMessage(
  sessionId: string,
  input: SubmitTurnInput,
): Promise<CommandResult<EnqueueMessageResponse>> {
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/queue`,
    "POST",
    buildTurnBody(input),
  );
}

export function updateSessionQueuedMessage(
  sessionId: string,
  itemId: string,
  content: string,
  projectId?: string | null,
): Promise<CommandResult<{ item: QueuedMessageItem }>> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}${query}`,
    "PATCH",
    { content },
  );
}

export function deleteSessionQueuedMessage(
  sessionId: string,
  itemId: string,
  projectId?: string | null,
): Promise<CommandResult<{ deleted: boolean }>> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}${query}`,
    "DELETE",
  );
}

export function sendSessionQueuedMessageNow(
  sessionId: string,
  itemId: string,
  projectId?: string | null,
): Promise<CommandResult<{ status: string; session_id: string; message_id: string }>> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/queue/${encodeURIComponent(itemId)}/send${query}`,
    "POST",
  );
}

export interface ReplaceTurnPreviewData {
  target_message_id: string;
  history_revision: number | null;
  turn_generation: number;
  has_active_tasks: boolean;
  active_query: boolean;
  active_jobs: Array<{ job_id: string; kind: string }>;
}

export async function previewReplaceSessionTurn(
  sessionId: string,
  messageId: string,
): Promise<CommandResult<ReplaceTurnPreviewData>> {
  try {
    const res = await apiFetch(
      `/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(messageId)}/replace-preview`,
      { method: "GET", credentials: "same-origin" },
    );
    if (!res.ok) return await parseError(res);
    const data = (await res.json().catch(() => null)) as ReplaceTurnPreviewData | null;
    if (!data || typeof data !== "object" || typeof data.target_message_id !== "string" || !data.target_message_id) {
      return {
        ok: false,
        status: res.status,
        code: "invalid_response",
        message: "Invalid replace preview payload",
      };
    }
    return { ok: true, status: res.status, data };
  } catch (exc) {
    return {
      ok: false,
      status: 0,
      code: "network_error",
      message: exc instanceof Error ? exc.message : "Network error",
    };
  }
}

export function replaceSessionTurn(
  sessionId: string,
  messageId: string,
  content: string,
  options?: {
    expected_history_revision?: number | null;
    expected_turn_generation?: number | null;
  },
): Promise<CommandResult<{ status: string; session_id: string; message_id: string }>> {
  const body: Record<string, unknown> = { content };
  if (
    options?.expected_history_revision !== undefined &&
    options.expected_history_revision !== null
  ) {
    body.expected_history_revision = options.expected_history_revision;
  }
  if (
    options?.expected_turn_generation !== undefined &&
    options.expected_turn_generation !== null
  ) {
    body.expected_turn_generation = options.expected_turn_generation;
  }
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(messageId)}/replace`,
    "POST",
    body,
  );
}

export function cancelSessionTurn(
  sessionId: string,
  projectId?: string | null,
): Promise<CommandResult<{ cancelled: boolean }>> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return sendCommand(`/api/sessions/${encodeURIComponent(sessionId)}/cancel${query}`, "POST");
}

export function respondSessionPermission(
  sessionId: string,
  requestId: string,
  decision: boolean,
  remember?: PermissionRemember,
  projectId?: string | null,
): Promise<CommandResult<{ resolved: boolean }>> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  const body: Record<string, unknown> = { decision };
  if (remember) body.remember = remember;
  return sendCommand(
    `/api/sessions/${encodeURIComponent(sessionId)}/permissions/${encodeURIComponent(requestId)}${query}`,
    "POST",
    body,
  );
}

export function updateSessionPreferences(
  sessionId: string,
  input: SessionPreferencesInput,
): Promise<CommandResult<SessionPreferencesResponse>> {
  const body: Record<string, unknown> = {};
  if (input.project_id) body.project_id = input.project_id;
  if (input.language !== undefined) body.language = input.language;
  if (input.selection !== undefined) body.selection = input.selection;
  if (input.thinking_enabled !== undefined) body.thinking_enabled = input.thinking_enabled;
  if (input.thinking_effort) body.thinking_effort = input.thinking_effort;
  return sendCommand(`/api/sessions/${encodeURIComponent(sessionId)}/preferences`, "PATCH", body);
}
