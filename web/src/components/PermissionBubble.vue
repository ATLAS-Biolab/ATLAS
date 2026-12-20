<template>
  <article
    v-if="request"
    ref="bubbleEl"
    class="permission-bubble"
    :class="{ 'assistant-card': Boolean(assistantRows) }"
  >
    <template v-if="assistantRows">
      <div v-if="!resolved" class="perm-row perm-main">
        <span class="assistant-kind-tag">{{ assistantTitle }}</span>
        <span v-if="queueCount > 1" class="perm-queue-badge" data-testid="permission-queue-badge">
          1 / {{ queueCount }}
        </span>
      </div>
      <dl v-if="!resolved" class="perm-assistant" data-testid="assistant-action">
        <div v-for="row in assistantRows" :key="row.label" class="assistant-field">
          <dt>{{ row.label }}</dt>
          <dd :class="{ 'perm-long': row.long }">{{ row.value }}</dd>
        </div>
      </dl>
      <p v-else class="perm-status assistant-resolved">{{ resolvedLabel }}</p>

      <footer v-if="!resolved" class="perm-row perm-foot perm-foot-end assistant-card-footer">
        <div class="perm-actions">
          <button
            type="button"
            class="fb-btn assistant-btn-secondary"
            :disabled="resolved !== null || submitting"
            @click="respond(false)"
          >
            {{ denyLabel }}
          </button>
          <button
            type="button"
            class="fb-btn fb-btn-primary assistant-btn-primary"
            :disabled="resolved !== null || submitting"
            @click="respond(true)"
          >
            {{ allowLabel }}
          </button>
        </div>
      </footer>
    </template>

    <template v-else>
      <div class="perm-row perm-main">
        <p class="perm-summary">
          <span v-if="subagentSourceLabel" class="perm-agent-tag" data-testid="permission-agent-tag">
            {{ subagentSourceLabel }}
          </span>
          <strong>{{ displayToolName }}</strong>
          <span class="perm-op">{{ request.operation }}</span>
        </p>
        <div class="perm-meta-right">
          <span v-if="queueCount > 1" class="perm-queue-badge" data-testid="permission-queue-badge">
            1 / {{ queueCount }}
          </span>
          <span v-if="!resolved && !explicitChoice" class="countdown" :title="countdownTitle">
            {{ Math.max(0, Math.ceil(remaining)) }}s
          </span>
          <p v-else-if="resolved" class="perm-status">{{ resolvedLabel }}</p>
        </div>
      </div>

      <div v-if="paramPreview && !resolved" class="perm-row perm-preview">
        <span class="param-preview" :title="paramPreview">{{ paramPreview }}</span>
        <button
          v-if="showParamsToggle"
          type="button"
          class="param-toggle"
          @click="toggleParams"
        >
          {{ paramsOpen ? t("chat.permission.collapse") : t("chat.permission.details") }}
        </button>
      </div>
      <pre v-if="paramsOpen && hasParams && !resolved" class="perm-params">{{ formattedParams }}</pre>

      <div v-if="!resolved" class="perm-row perm-foot" :class="{ 'perm-foot-end': !showRememberSelect }">
        <div v-if="showRememberSelect" class="remember-select">
          <AtlasSelect
            data-testid="remember-select"
            size="sm"
            :aria-label="t('chat.permission.rememberAria')"
            :model-value="rememberValue"
            :options="rememberOptions"
            @update:model-value="onRememberChange"
          />
        </div>
        <div class="perm-actions">
          <button type="button" class="fb-btn" :disabled="resolved !== null || submitting" @click="respond(false)">
            {{ denyLabel }}
          </button>
          <button type="button" class="fb-btn fb-btn-primary" :disabled="resolved !== null || submitting" @click="respond(true)">
            {{ allowLabel }}
          </button>
        </div>
      </div>
      <div v-if="!resolved && !explicitChoice" class="perm-bar" :style="{ width: pct + '%' }"></div>
    </template>
  </article>
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { t } from "@/i18n";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import { formatToolDisplayName } from "@/lib/toolDisplay";
import type { PermissionRequestPayload, PermissionRemember } from "@/types/message";

const props = withDefaults(
  defineProps<{ request: PermissionRequestPayload | null; queueCount?: number }>(),
  { queueCount: 1 },
);
const emit = defineEmits<{
  respond: [decision: boolean, remember: PermissionRemember];
  timeout: [];
  "details-toggle": [open: boolean];
}>();

const bubbleEl = ref<HTMLElement | null>(null);

const displayToolName = computed(() => formatToolDisplayName(props.request?.tool_name));
const subagentSourceLabel = computed(() => {
  const name = props.request?.agent_name?.trim();
  const id = props.request?.agent_id?.trim();
  return name || id || "";
});
const showRememberSelect = computed(() => props.request?.allow_remember !== false);

// 个人助手建项目 / 派任务：每次都问，无「不再提示」。
const assistantTitle = computed(() =>
  props.request?.tool_name === "project_create"
    ? t("chat.permission.assistant.createTitle")
    : t("chat.permission.assistant.dispatchTitle"),
);
const assistantRows = computed(() => {
  const tool = props.request?.tool_name;
  const raw = props.request?.parameters;
  if ((tool !== "project_create" && tool !== "project_dispatch") || !raw || typeof raw !== "object") {
    return null;
  }
  const p = raw as Record<string, unknown>;
  const text = (key: string) => (typeof p[key] === "string" ? (p[key] as string).trim() : "");
  if (tool === "project_create") {
    const rows = [{ label: t("chat.permission.assistant.name"), value: text("name"), long: false }];
    if (text("description")) {
      rows.push({ label: t("chat.permission.assistant.description"), value: text("description"), long: true });
    }
    return rows;
  }
  const rows = [
    { label: t("chat.permission.assistant.project"), value: text("project_name") || text("project_id"), long: false },
  ];
  if (!text("session_id")) {
    const title = text("new_title");
    rows.push({
      label: t("chat.permission.assistant.session"),
      value: title
        ? t("chat.permission.assistant.newSessionTitled", { title })
        : t("chat.permission.assistant.newSession"),
      long: false,
    });
  }
  rows.push({ label: t("chat.permission.assistant.instruction"), value: text("instruction"), long: true });
  return rows;
});
const explicitChoice = computed(() => props.request?.timeout_seconds === null);

type Remember = PermissionRemember;
const remember = ref<Remember>(null);
const lastRemember = ref<Remember>(null);
const paramsOpen = ref(false);
function toggleParams() {
  paramsOpen.value = !paramsOpen.value;
  emit("details-toggle", paramsOpen.value);
  if (paramsOpen.value) {
    void nextTick(() => {
      bubbleEl.value?.scrollIntoView?.({ block: "nearest" });
    });
  }
}
const rememberLabels = computed<Record<NonNullable<Remember>, string>>(() => ({
  session: t("chat.permission.rememberSession"),
  global: t("chat.permission.rememberGlobal"),
}));
const rememberOptions = computed(() => {
  const opts = [
    { value: "", label: t("chat.permission.askEveryTime") },
    { value: "session", label: t("chat.permission.rememberSession") },
  ];
  // 子代理确认仅限当前子代理会话内记忆，不开放全局「始终允许」。
  if (!subagentSourceLabel.value) {
    opts.push({ value: "global", label: t("chat.permission.rememberGlobal") });
  }
  return opts;
});
const rememberValue = computed(() => remember.value ?? "");
function onRememberChange(value: string) {
  remember.value = value === "" ? null : (value as NonNullable<Remember>);
}

const formattedParams = computed(() => {
  if (!props.request) return "";
  try {
    return JSON.stringify(props.request.parameters, null, 2);
  } catch {
    return String(props.request.parameters);
  }
});

const hasParams = computed(() => {
  const p = props.request?.parameters;
  if (!p) return false;
  if (typeof p !== "object") return true;
  return Object.keys(p).length > 0;
});

function compactParamPreview(params: Record<string, unknown>): string {
  const url = params.url;
  if (typeof url === "string" && url) return url;
  const command = params.command;
  if (typeof command === "string" && command) return command;
  const path = params.path ?? params.file_path;
  if (typeof path === "string" && path) return path;
  try {
    const flat = JSON.stringify(params);
    return flat.length > 96 ? `${flat.slice(0, 93)}…` : flat;
  } catch {
    return "";
  }
}

const paramPreview = computed(() => {
  const p = props.request?.parameters;
  if (!p || typeof p !== "object") return typeof p === "string" ? p : "";
  return compactParamPreview(p as Record<string, unknown>);
});

const showParamsToggle = computed(() => {
  if (!hasParams.value) return false;
  return formattedParams.value.includes("\n") || formattedParams.value.length > paramPreview.value.length + 8;
});

const allowLabel = computed(() =>
  explicitChoice.value ? t("common.confirm") : t("chat.permission.allow"),
);
const denyLabel = computed(() =>
  explicitChoice.value ? t("chat.permission.skip") : t("chat.permission.deny"),
);

const timeoutSeconds = computed(() => {
  const v = (props.request as Record<string, unknown> | null)?.timeout_seconds;
  return typeof v === "number" && v > 0 ? v : 60;
});

const defaultDecision = computed(() => {
  const v = (props.request as Record<string, unknown> | null)?.default_decision;
  return typeof v === "boolean" ? v : false;
});

const defaultLabel = computed(() =>
  defaultDecision.value ? t("chat.permission.allow") : t("chat.permission.deny"),
);

const remaining = ref(0);
const resolved = ref<null | "allowed" | "denied" | "timeout">(null);
const submitting = ref(false);
let timer: ReturnType<typeof setInterval> | null = null;
let deadline = 0;

const resolvedLabel = computed(() => {
  if (resolved.value === "timeout") {
    return t("chat.permission.timedOut", {
      decision: defaultLabel.value || t("chat.permission.deny"),
    });
  }
  if (resolved.value === "denied") return t("chat.permission.denied");
  if (resolved.value === "allowed") {
    return lastRemember.value
      ? t("chat.permission.allowedWithScope", { scope: rememberLabels.value[lastRemember.value] })
      : t("chat.permission.allowed");
  }
  return "";
});

function startCountdown() {
  stopCountdown();
  resolved.value = null;
  submitting.value = false;
  remember.value = null;
  lastRemember.value = null;
  paramsOpen.value = false;
  if (!props.request || explicitChoice.value) return;
  const totalMs = timeoutSeconds.value * 1000;
  const receivedAt =
    typeof props.request.received_at_ms === "number" ? props.request.received_at_ms : Date.now();
  const remainingMs = totalMs - Math.max(0, Date.now() - receivedAt);
  if (props.request.timed_out || remainingMs <= 0) {
    remaining.value = 0;
    resolved.value = "timeout";
    emit("timeout");
    return;
  }
  deadline = Date.now() + remainingMs;
  remaining.value = remainingMs / 1000;
  timer = setInterval(() => {
    remaining.value = (deadline - Date.now()) / 1000;
    if (remaining.value <= 0) {
      stopCountdown();
      remaining.value = 0;
      resolved.value = "timeout";
      // 服务端 asyncio.wait_for 是超时的唯一真相源；客户端到期不回发 decision: false，
      // 避免与服务端竞态把 permission_timeout 伪装成 user_declined。
      emit("timeout");
    }
  }, 250);
}

function stopCountdown() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
}

function respond(decision: boolean) {
  if (resolved.value !== null || submitting.value) return;
  if (explicitChoice.value) {
    submitting.value = true;
    emit("respond", decision, null);
    return;
  }
  resolved.value = decision ? "allowed" : "denied";
  const rem: Remember =
    decision && showRememberSelect.value && !(subagentSourceLabel.value && remember.value === "global")
      ? remember.value
      : null;
  if (decision && rem) lastRemember.value = rem;
  stopCountdown();
  emit("respond", decision, rem);
}

const pct = computed(() => {
  if (timeoutSeconds.value <= 0) return 0;
  return Math.max(0, Math.min(100, (remaining.value / timeoutSeconds.value) * 100));
});

const countdownTitle = computed(() =>
  t("chat.permission.countdownTitle", { decision: defaultLabel.value }),
);

watch(
  () => props.request?.request_id,
  () => {
    if (props.request) startCountdown();
    else stopCountdown();
  },
  { immediate: true },
);

watch(
  () => props.request?.timed_out,
  (timedOut) => {
    if (timedOut) {
      stopCountdown();
      remaining.value = 0;
      submitting.value = false;
      resolved.value = "timeout";
    }
  },
);

watch(
  () => props.request?.retry_nonce,
  (nonce, prev) => {
    if (nonce && nonce !== prev && props.request && !props.request.timed_out) {
      submitting.value = false;
      if (resolved.value !== "timeout") {
        startCountdown();
      }
    }
  },
);

onUnmounted(stopCountdown);
</script>

<style scoped>
.permission-bubble {
  position: relative;
  margin: 0;
  padding: 10px 12px 12px;
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 14px;
  background: var(--bg, #fff);
  box-shadow: var(--shadow-sm, 0 1px 2px rgba(11, 12, 14, 0.05));
  overflow: hidden;
}
.perm-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.perm-main {
  justify-content: space-between;
  margin-bottom: 6px;
}
.perm-summary {
  margin: 0;
  min-width: 0;
  font-size: 13px;
  line-height: 1.4;
  color: var(--ink, #0b0c0e);
}
.perm-summary strong {
  font-weight: 650;
}
.perm-agent-tag {
  display: inline-block;
  margin-right: 6px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: var(--blue-soft, rgba(29, 116, 213, 0.12));
  color: var(--blue, #1d74d5);
  vertical-align: middle;
}
.perm-op {
  margin-left: 6px;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 12px;
  color: var(--muted, #6b7079);
}
.perm-meta-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
.perm-queue-badge {
  flex: none;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--ink-2, #3a3d44);
  background: var(--surface-2, #f3f4f6);
  padding: 2px 7px;
  border-radius: 999px;
}
.countdown {
  flex: none;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--muted, #6b7079);
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid var(--line, #ebecf0);
}
.perm-status {
  margin: 0;
  flex: none;
  font-size: 11px;
  color: var(--muted, #6b7079);
  white-space: nowrap;
}
.perm-preview {
  margin-bottom: 8px;
}
.param-preview {
  flex: 1;
  min-width: 0;
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  line-height: 1.45;
  color: var(--ink-2, #3a3d44);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.param-toggle {
  flex: none;
  border: 0;
  padding: 0;
  background: transparent;
  font: inherit;
  font-size: 11px;
  color: var(--muted, #6b7079);
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}
.param-toggle:hover {
  color: var(--ink, #0b0c0e);
}
.perm-params {
  margin: 0 0 8px;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid var(--line, #ebecf0);
  background: var(--surface-2, #fafafa);
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 11px;
  line-height: 1.45;
  max-height: 5.5rem;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--ink-2, #3a3d44);
}
.perm-foot {
  justify-content: space-between;
  gap: 10px;
}
.perm-foot-end {
  justify-content: flex-end;
}
.remember-select {
  flex: 0 1 auto;
  width: fit-content;
  min-width: 0;
  max-width: 14rem;
}
.remember-select :deep(.atlas-select-root),
.remember-select :deep(.atlas-select-trigger) {
  width: auto;
}
.remember-select :deep(.atlas-select-value) {
  flex: 0 1 auto;
}
.remember-select :deep(.atlas-select-trigger) {
  gap: 6px;
  min-height: 28px;
  padding: 0 10px;
  font-size: 11px;
  border-color: var(--line-strong, #c9ccd3);
}
.perm-actions {
  display: flex;
  flex: none;
  gap: 6px;
}
.fb-btn {
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 999px;
  padding: 5px 12px;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  background: var(--bg, #fff);
  color: var(--ink, #0b0c0e);
  transition: background 0.15s ease, border-color 0.15s ease;
}
.fb-btn:hover:not(:disabled) {
  background: var(--surface-2, #f2f3f6);
  border-color: var(--ink-2, #3a3d44);
}
.fb-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.fb-btn-primary {
  background: var(--ink, #0b0c0e);
  border-color: var(--ink, #0b0c0e);
  color: var(--bg, #fff);
}
.fb-btn-primary:hover:not(:disabled) {
  background: var(--ink-2, #3a3d44);
  border-color: var(--ink-2, #3a3d44);
  color: var(--bg, #fff);
}
.perm-bar {
  position: absolute;
  left: 0;
  bottom: 0;
  height: 2px;
  background: var(--line-strong, #c9ccd3);
  transition: width 0.25s linear;
}
.permission-bubble :focus,
.permission-bubble :focus-visible {
  outline: none;
  box-shadow: none;
}

/* Composer top-extension drawer for Personal Assistant project_create / project_dispatch */
.permission-bubble.assistant-card {
  padding: 16px 20px 15px;
  border: 1px solid color-mix(in srgb, var(--ink, #11181c) 10%, transparent);
  border-bottom: 0;
  border-radius: 16px 16px 0 0;
  background: var(--composer-bg, var(--bg, #ffffff));
  box-shadow: none;
}
[data-theme="dark"] .permission-bubble.assistant-card {
  border-color: rgba(255, 255, 255, 0.1);
  border-bottom: 0;
  background: var(--composer-bg, #1b1e26);
  box-shadow: none;
}
.perm-assistant {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin: 0;
}
.assistant-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.perm-assistant dt {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  line-height: 1.35;
  letter-spacing: -0.015em;
  color: var(--ink, #11181c);
}
.perm-assistant dd {
  margin: 0;
  min-width: 0;
  font-size: 13.5px;
  font-weight: 400;
  line-height: 1.55;
  color: var(--muted, #71717a);
  overflow-wrap: anywhere;
}
.perm-assistant dd.perm-long {
  max-height: 136px;
  overflow-y: auto;
  white-space: pre-wrap;
}
.assistant-resolved {
  font-size: 13px;
}
.permission-bubble.assistant-card .assistant-card-footer {
  margin-top: 16px;
  justify-content: flex-end;
  align-items: center;
}
.assistant-kind-tag {
  display: inline-flex;
  align-items: center;
  margin-bottom: 12px;
  padding: 4px 11px;
  border-radius: 999px;
  background: color-mix(in srgb, #1d74d5 11%, transparent);
  color: #1d74d5;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.01em;
  user-select: none;
}
[data-theme="dark"] .assistant-kind-tag {
  background: color-mix(in srgb, #60a5fa 16%, transparent);
  color: #93c5fd;
}
.assistant-card-footer .perm-actions {
  gap: 8px;
}
.permission-bubble.assistant-card .assistant-btn-secondary {
  border: 0;
  border-radius: 999px;
  padding: 7px 17px;
  font-size: 13px;
  font-weight: 550;
  background: color-mix(in srgb, var(--ink, #11181c) 5.5%, transparent);
  color: var(--ink-2, #3f3f46);
  transition:
    background 0.18s ease,
    color 0.18s ease,
    transform 0.16s cubic-bezier(0.22, 1, 0.36, 1);
}
.permission-bubble.assistant-card .assistant-btn-secondary:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink, #11181c) 10%, transparent);
  color: var(--ink, #11181c);
}
.permission-bubble.assistant-card .assistant-btn-primary {
  border: 0;
  border-radius: 999px;
  padding: 7px 20px;
  font-size: 13px;
  font-weight: 600;
  background: var(--ink, #11181c);
  color: var(--bg, #ffffff);
  box-shadow: 0 2px 8px -2px color-mix(in srgb, var(--ink, #11181c) 28%, transparent);
  transition:
    background 0.18s ease,
    transform 0.16s cubic-bezier(0.22, 1, 0.36, 1),
    box-shadow 0.18s ease;
}
.permission-bubble.assistant-card .assistant-btn-primary:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink, #11181c) 86%, var(--bg, #ffffff));
  transform: translateY(-1px);
  box-shadow: 0 6px 14px -4px color-mix(in srgb, var(--ink, #11181c) 34%, transparent);
}
.permission-bubble.assistant-card .assistant-btn-primary:active:not(:disabled),
.permission-bubble.assistant-card .assistant-btn-secondary:active:not(:disabled) {
  transform: scale(0.96);
}
</style>
