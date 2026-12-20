import type { ComposerContext } from "@/composables/useComposerContext";
import type {
  DisplayMessage,
  MountedMcp,
  PermissionRequestPayload,
  ResolvedModelRef,
} from "@/types/message";

export type StreamEventType =
  | "stream.snapshot"
  | "item.started"
  | "item.delta"
  | "item.completed"
  | "run.state"
  | "turn.replaced"
  | "session.updated"
  | "notice"
  | "permission.updated"
  | "activity.seen"
  | "auth.revoked";

export interface StreamEvent<T = Record<string, unknown>> {
  seq: number;
  event_id: string;
  type: StreamEventType;
  timestamp: string;
  session_id: string;
  root_session_id: string;
  run_id?: string | null;
  parent_tool_call_id?: string | null;
  payload: T;
}

export interface StreamingItemSnapshot {
  item_id: string;
  message_type: string;
  text?: string;
  text_done?: boolean;
  reasoning?: string;
  reasoning_done?: boolean;
  display_content?: string;
  display_style?: string;
  tool_name?: string | null;
  tool_call_id?: string | null;
  data?: Record<string, unknown>;
}

export interface ActiveRunSnapshot {
  run_id: string;
  session_id: string;
  state:
    | "accepted"
    | "running"
    | "waiting_subagents"
    | "done"
    | "failed"
    | "cancelled"
    | "interrupted";
  phase?: string | null;
  iteration?: number | null;
  tool_name?: string | null;
  agent_id?: string | null;
  agent_name?: string | null;
  parent_run_id?: string | null;
  parent_tool_call_id?: string | null;
  resumed_from?: string | null;
  output?: string | null;
  progress_message?: DisplayMessage | null;
  created_at?: string | null;
}

export interface SessionThinkingPayload {
  selection?: string;
  thinking_enabled?: boolean;
  thinking_effort?: string | null;
}

export interface SessionPreferencesPayload {
  language?: string | null;
  selection?: string | null;
  thinking_payload?: SessionThinkingPayload | null;
}

export interface QueuedMessageAttachment {
  path: string;
  name?: string;
  mime_type?: string;
  size?: number;
  kind?: "image" | "file";
  sha256?: string;
}

export interface QueuedMessageItem {
  id: string;
  content: string;
  attachments?: QueuedMessageAttachment[];
  composer_context?: ComposerContext;
  created_at: string;
}

export interface StreamSnapshotPayload {
  snapshot_seq: number;
  messages: DisplayMessage[];
  streaming_items: StreamingItemSnapshot[];
  active_runs: ActiveRunSnapshot[];
  pending_permissions: PermissionRequestPayload[];
  has_more?: boolean;
  oldest_index?: number | null;
  total?: number;
  querying?: boolean;
  mounted_mcp?: MountedMcp[];
  preferences?: SessionPreferencesPayload;
  queued_messages?: QueuedMessageItem[];
}

export interface ItemStartedPayload {
  item_id: string;
  message_type: string;
  display_content?: string;
  display_style?: string;
  tool_name?: string | null;
  tool_call_id?: string | null;
  data?: Record<string, unknown>;
  created_at?: string;
}

export interface ItemDeltaPayload {
  item_id: string;
  channel: "text" | "reasoning";
  delta: string;
  done?: boolean;
}

export interface ItemCompletedPayload {
  item: DisplayMessage;
}

export interface RunStatePayload {
  state:
    | "accepted"
    | "running"
    | "waiting_subagents"
    | "done"
    | "failed"
    | "cancelled"
    | "interrupted";
  phase?: string | null;
  iteration?: number | null;
  tool_name?: string | null;
  agent_id?: string | null;
  agent_name?: string | null;
  parent_run_id?: string | null;
  resumed_from?: string | null;
  project_id?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  output?: string | null;
  resolved_model?: ResolvedModelRef | null;
  error?: { code?: string; message?: string; details?: Record<string, unknown> } | null;
}

export interface TurnReplacedPayload {
  message_id: string;
  replaces_message_id: string;
  user_message: DisplayMessage;
  removed_message_ids: string[];
  cancelled_jobs: { job_id?: string; kind?: string }[];
  cancel_failures: { job_id?: string; kind?: string; message?: string }[];
}

export interface SessionUpdatedPayload {
  title?: string;
  selection?: string;
  thinking_payload?: SessionThinkingPayload | null;
  route_reason?: string;
  resolved_model?: ResolvedModelRef;
  degraded_from?: ResolvedModelRef;
  mounted_mcp?: MountedMcp[];
  job?: Record<string, unknown>;
  workspace_paths?: string[];
  queued_messages?: QueuedMessageItem[];
}

export interface NoticePayload {
  level: "info" | "warning" | "error";
  message: string;
  code?: string;
  title?: string;
  details?: Record<string, unknown>;
  notification_id?: string;
}

export interface PermissionUpdatedPayload {
  status: "pending" | "resolved" | "timed_out";
  request_id: string;
  request?: PermissionRequestPayload;
  decision?: boolean;
  default?: boolean;
}

export interface ActivitySeenPayload {
  session_id: string;
  run_id: string;
}

export interface AuthRevokedPayload {
  reason: string;
  message?: string;
}

/**
 * Isolated client-side state for one sub-agent run, keyed by `runId` in `chat.subagentRuns`.
 * Strictly separated from main-session `chat.messages[]` so background sub-agent progress
 * can never disturb main-agent streaming, auto-scroll, or thinking/tool traces.
 */
export interface SubagentRunState {
  runId: string;
  sessionId: string;
  agentId: string;
  agentName?: string;
  parentRunId?: string;
  parentToolCallId?: string;
  status: string;
  progress: string;
  output: string;
  createdAt?: string;
  messages: DisplayMessage[];
}
