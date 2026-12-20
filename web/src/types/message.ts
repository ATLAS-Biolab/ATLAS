export interface DisplayMessage {
  id: string;
  session_id: string;
  message_type: string;
  display_content: string;
  display_style?: string;
  is_error?: boolean;
  message_index?: number;
  data?: Record<string, unknown>;
  agent_id?: string;
  run_id?: string;
  tool_name?: string | null;
  tool_call_id?: string | null;
  created_at?: string;
}

export interface PermissionRequestPayload {
  request_id: string;
  tool_name: string;
  operation: string;
  parameters: Record<string, unknown>;
  timeout_seconds?: number | null;
  default_decision?: boolean;
  /** False for force-ask rules or always_confirm tools; hides remember selector. */
  allow_remember?: boolean;
  agent_id?: string | null;
  agent_name?: string | null;
  run_id?: string | null;
  /** Client-side enqueue timestamp (epoch ms) for accurate remaining TTL across queued cards. */
  received_at_ms?: number;
  /** Client-side flag set when server `permission.updated(timed_out)` arrives for the active head card. */
  timed_out?: boolean;
  /** Client-side counter bumped when submitting the approval fails, re-enabling retry. */
  retry_nonce?: number;
}

export type PermissionRemember = "session" | "global" | null;

export interface PermissionResponsePayload {
  request_id: string;
  decision: boolean;
  remember?: PermissionRemember;
}

export interface ResolvedModelRef {
  model_id: string;
  provider_id: string;
  route_reason?: string;
  was_auto?: boolean;
  selection_source?: string;
}

export interface MountedMcp {
  slug: string;
  name: string;
  tool_count: number;
  /** 注册到本会话的工具名（mcp__{slug}__{tool}）。 */
  tools?: string[];
  /** 发现失败但仍以缓存/静态目录挂载时的原因，正常为 null。 */
  error?: string | null;
}

export interface UiBlock {
  kind: string;
  title?: string;
  payload: Record<string, unknown>;
}
