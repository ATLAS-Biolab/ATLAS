<template>
  <!-- 挂载到 body，避免被 .chat 的 isolation: isolate 层叠上下文锁在侧栏 .pane-head 下方 -->
  <Teleport to="body">
    <BaseDialog
      :open="open"
      :title="card ? title : t('chat.subagent.fallbackName')"
      :status="card ? subagentStateLabel(card.status) : undefined"
      :status-tone="
        card && normalizeSubagentStatus(card.status) === 'failed'
          ? 'danger'
          : 'accent'
      "
      size="lg"
      fill
      @close="close"
    >
      <div v-if="card" class="subagent-detail">
        <p v-if="loading" class="subagent-detail-empty">
          {{ t("chat.subagent.loadingProcess") }}
        </p>
        <template v-else>
          <div v-if="hasMore" class="chat-load-older">
            <button
              type="button"
              class="chat-load-older-btn"
              :disabled="loadingOlder"
              @click="loadOlder"
            >
              {{ loadingOlder ? t("common.loading") : t("chat.history.loadOlder") }}
            </button>
          </div>
          <button
            v-if="detailTask"
            ref="taskEl"
            type="button"
            class="subagent-detail-task"
            :class="{
              expanded: taskExpanded,
              clampable: taskClampable,
            }"
            :title="
              !taskClampable
                ? undefined
                : taskExpanded
                  ? t('chat.subagent.collapseTasks')
                  : t('chat.subagent.expandTasks')
            "
            :aria-expanded="taskExpanded"
            :disabled="!taskClampable"
            @click="toggleTask"
          >
            {{ detailTask }}
          </button>
          <div v-if="detailProcess.length" class="process-fold subagent-detail-fold">
            <button type="button" class="process-sum" @click="processOpen = !processOpen">
              <span class="process-label">
                <span>{{ t("chat.process.label") }}</span>
                <template v-if="processDuration">{{ " " }}<span class="process-duration">{{ processDuration }}</span></template>
              </span>
              <AtlasIcon
                class="process-chev"
                :class="{ open: processOpen }"
                name="i-chevron"
                size="sm"
              />
            </button>
            <div v-if="processOpen" ref="processBodyEl" class="process-body">
              <div v-for="msg in detailProcess" :key="msg.id" class="process-item">
                <ImageGenerationCard
                  v-if="stepKind(msg) === 'trace' && isImageGenTrace(msg) && isStepRunning(msg)"
                  :message="msg"
                />
                <div
                  v-else-if="stepKind(msg) === 'trace'"
                  class="process-trace"
                  :class="{ open: isStepOpen(msg), err: isErrorTrace(msg) }"
                >
                  <button
                    type="button"
                    class="trace-ln process-step-sum"
                    :class="{ 'is-static': !traceHasBody(msg) }"
                    @click="traceHasBody(msg) && toggleStep(msg)"
                  >
                    <AtlasIcon class="trace-ln-ic" :name="traceIcon(msg, resolvedIds)" size="sm" />
                    <span class="k">{{ traceTitle(msg, resolvedIds) }}</span>
                    <span
                      v-if="isDegradedTrace(msg)"
                      class="trace-degraded"
                      :title="t('chat.trace.degradedHint')"
                    >
                      {{ t("chat.trace.degraded") }}
                    </span>
                    <span v-if="traceSummary(msg)" class="v muted">{{ traceSummary(msg) }}</span>
                    <span v-if="isStepRunning(msg)" class="trace-run">
                      <i class="dot" />{{ t("chat.trace.running") }}
                    </span>
                    <AtlasIcon
                      v-if="traceHasBody(msg)"
                      class="process-step-chev"
                      :class="{ open: isStepOpen(msg) }"
                      name="i-chevron"
                      size="sm"
                    />
                  </button>
                  <pre
                    v-if="isStepOpen(msg) && traceBody(msg)"
                    class="trace-body"
                    :class="{ 'trace-body--thinking': isThinkingTrace(msg) }"
                  >{{ traceBody(msg) }}</pre>
                </div>
                <div v-else-if="stepKind(msg) === 'error'" class="trace-ln trace-ln--hist-err">
                  {{ subagentErrorText(msg, { historical: true }) }}
                </div>
                <div
                  v-else-if="stepKind(msg) === 'agent' && assistantVisibleText(msg.display_content)"
                  class="process-narration"
                >
                  <MarkdownMessage
                    v-if="useMarkdown(msg)"
                    class="atext"
                    :content="assistantVisibleText(msg.display_content)"
                    :project-id="projectId"
                    :session-id="sessionId"
                    @open-file="forwardOpenFile"
                  />
                  <div v-else class="atext">{{ assistantVisibleText(msg.display_content) }}</div>
                </div>
              </div>
            </div>
          </div>
          <section class="subagent-detail-answer">
            <MarkdownMessage
              v-if="detailAnswer"
              class="subagent-detail-md"
              :content="detailAnswer"
              :interactive="linkWorkspacePaths"
              :project-id="projectId"
              :session-id="sessionId"
              @open-file="forwardOpenFile"
            />
            <div
              v-for="errMsg in detailErrors"
              :key="`sub-err-${errMsg.id}`"
              class="atext err-text"
            >
              {{ subagentErrorText(errMsg) }}
            </div>
            <p
              v-if="!detailAnswer && !detailErrors.length && !subagentRunning"
              class="subagent-detail-empty"
            >
              {{ t("chat.subagent.noContent") }}
            </p>
          </section>
        </template>
      </div>
    </BaseDialog>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from "vue";
import { t } from "@/i18n";
import { formatRunDuration } from "@/lib/formatTime";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import ImageGenerationCard from "@/components/ImageGenerationCard.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import { fetchSessionMessage, fetchSessionMessagesPage } from "@/lib/sessionMessages";
import {
  mergeSubagentDetailTranscript,
  splitSubagentLatestTurn,
} from "@/lib/subagentDelegation";
import {
  findFinalResponses,
  joinFinalResponseText,
  shouldOmitFromProcessFold,
} from "@/lib/finalResponse";
import { isThinkingTrace, interleavePersistedThinking } from "@/lib/thinkingTrace";
import { isImageGenTrace, isTraceStepRunning, resolvedToolCallIds } from "@/lib/toolTrace";
import type { DisplayMessage } from "@/types/message";
import {
  assistantVisibleText,
  earliestCreatedAt,
  errorMessageText,
  isDegradedTrace,
  isErrorTrace,
  isSubagentCardActive,
  latestCreatedAt,
  normalizeSubagentStatus,
  parseMessageTime,
  renderKind,
  subagentSessionId,
  subagentStateLabel,
  traceBody,
  traceHasBody,
  traceIcon,
  traceSummary,
  traceTitle,
  useMarkdown,
  type SubagentCard,
} from "./chatTurnHelpers";

const props = defineProps<{
  open: boolean;
  card: SubagentCard | null;
  title: string;
  liveSteps: DisplayMessage[];
  querying?: boolean;
  waitingForAssistantChoice?: boolean;
  linkWorkspacePaths?: boolean;
  projectId?: string | null;
  sessionId?: string | null;
}>();

const emit = defineEmits<{
  close: [];
  "open-file": [path: string];
}>();

const loading = ref(false);
const processOpen = ref(false);
const taskExpanded = ref(false);
const taskClampable = ref(false);
const taskEl = ref<HTMLButtonElement | null>(null);
const processBodyEl = ref<HTMLDivElement | null>(null);
const transcript = ref<DisplayMessage[]>([]);
const firstUser = ref<DisplayMessage | null>(null);
const hasMore = ref(false);
const oldestIndex = ref<number | null>(null);
const loadingOlder = ref(false);
const stepOverride = reactive(new Map<string, boolean>());
let loadGen = 0;

function forwardOpenFile(payload: { path?: string } | string | undefined) {
  const path = typeof payload === "string" ? payload : payload?.path;
  if (path) emit("open-file", path);
}

function measureTask() {
  const el = taskEl.value;
  if (!el || taskExpanded.value) return;
  taskClampable.value = el.scrollHeight > el.clientHeight + 1;
}

function toggleTask() {
  if (!taskClampable.value) return;
  taskExpanded.value = !taskExpanded.value;
}

function resetState() {
  transcript.value = [];
  firstUser.value = null;
  hasMore.value = false;
  oldestIndex.value = null;
  loadingOlder.value = false;
  loading.value = false;
  processOpen.value = false;
  taskExpanded.value = false;
  taskClampable.value = false;
  stepOverride.clear();
}

function close() {
  loadGen += 1;
  resetState();
  emit("close");
}

async function loadCardTranscript(card: SubagentCard) {
  const gen = ++loadGen;
  const targetSessionId = subagentSessionId(card.runId, card.sessionId);
  resetState();
  loading.value = true;
  try {
    const page = targetSessionId
      ? await fetchSessionMessagesPage(targetSessionId, { includeFirstUser: true })
      : { items: [], has_more: false, oldest_index: null as number | null, first_user: null };
    if (gen !== loadGen) return;
    transcript.value = page.items;
    firstUser.value = page.first_user ?? null;
    hasMore.value = Boolean(page.has_more);
    oldestIndex.value = page.oldest_index ?? null;
    if (
      (subagentRunning.value && detailProcess.value.length > 0) ||
      detailProcess.value.some((msg) => isThinkingTrace(msg))
    ) {
      processOpen.value = true;
    }
  } catch {
    if (gen !== loadGen) return;
    transcript.value = [];
  } finally {
    if (gen === loadGen) {
      loading.value = false;
      await nextTick();
      measureTask();
      if (subagentRunning.value) scrollProcessToBottom();
    }
  }
}

watch(
  () => [props.open, props.card?.runId ?? "", props.card?.sessionId ?? ""] as const,
  ([isOpen, runId, sessionId], prev) => {
    const [wasOpen, prevRunId, prevSessionId] = prev ?? [false, "", ""];
    if (!isOpen || !props.card) {
      if (wasOpen) {
        loadGen += 1;
        resetState();
      }
      return;
    }
    if (!wasOpen || runId !== prevRunId || sessionId !== prevSessionId) {
      void loadCardTranscript(props.card);
    }
  },
  { immediate: true },
);

async function loadOlder() {
  if (!props.card) return;
  const targetSessionId = subagentSessionId(props.card.runId, props.card.sessionId);
  if (!targetSessionId || loadingOlder.value || !hasMore.value || oldestIndex.value == null) {
    return;
  }
  const gen = loadGen;
  loadingOlder.value = true;
  try {
    const page = await fetchSessionMessagesPage(targetSessionId, {
      beforeIndex: oldestIndex.value,
    });
    if (gen !== loadGen) return;
    const seen = new Set(transcript.value.map((item) => item.id));
    const older = page.items.filter((item) => !seen.has(item.id));
    transcript.value = [...older, ...transcript.value];
    hasMore.value = Boolean(page.has_more);
    oldestIndex.value = page.oldest_index ?? oldestIndex.value;
  } finally {
    if (gen === loadGen) loadingOlder.value = false;
  }
}

const subagentRunning = computed(() =>
  Boolean(props.card && isSubagentCardActive(props.card)),
);

function scrollProcessToBottom() {
  const el = processBodyEl.value;
  if (!el) return;
  el.scrollTop = el.scrollHeight;
}

const mergedTranscript = computed((): DisplayMessage[] =>
  mergeSubagentDetailTranscript(transcript.value, props.liveSteps),
);

const latestTurnSlice = computed(() => splitSubagentLatestTurn(mergedTranscript.value));

const resolvedIds = computed(() => resolvedToolCallIds(mergedTranscript.value));
const lastMergedId = computed(() => mergedTranscript.value[mergedTranscript.value.length - 1]?.id);

function stepKind(msg: DisplayMessage) {
  return renderKind(msg, {
    querying: subagentRunning.value,
    resolvedCallIds: resolvedIds.value,
  });
}

function isStepRunning(msg: DisplayMessage): boolean {
  if (props.waitingForAssistantChoice) return false;
  return isTraceStepRunning(msg, {
    querying: subagentRunning.value,
    lastMessageId: lastMergedId.value,
    resolvedCallIds: resolvedIds.value,
  });
}

function subagentErrorText(
  msg: DisplayMessage,
  opts: { historical?: boolean } = {},
): string {
  const rawCode = msg.data?.error_code;
  const code = typeof rawCode === "string" ? rawCode.trim() : "";
  if (code === "run_interrupted") {
    return opts.historical
      ? t("chat.subagent.interruptedHistorical")
      : t("chat.subagent.interrupted");
  }
  return errorMessageText(msg);
}

function isStepOpen(msg: DisplayMessage): boolean {
  return stepOverride.get(msg.id) ?? isThinkingTrace(msg);
}

async function hydrateStep(msg: DisplayMessage) {
  const omitted = Boolean(msg.data?.details_omitted) || Boolean(msg.data?.reasoning_omitted);
  if (!omitted) return;
  const targetSessionId =
    msg.session_id || (props.card ? subagentSessionId(props.card.runId, props.card.sessionId) : "");
  const messageId = String(msg.data?.source_message_id || msg.id || "");
  if (!targetSessionId || !messageId) return;
  const full = await fetchSessionMessage(targetSessionId, messageId);
  if (!full) return;
  transcript.value = transcript.value.map((item) => (item.id === full.id ? full : item));
}

function toggleStep(msg: DisplayMessage) {
  const next = !isStepOpen(msg);
  stepOverride.set(msg.id, next);
  if (next) void hydrateStep(msg);
}

const detailFinalMsgs = computed((): DisplayMessage[] =>
  findFinalResponses(latestTurnSlice.value.latestTurn),
);

const detailProcess = computed((): DisplayMessage[] => {
  const list = mergedTranscript.value;
  const { latestTurnStart } = latestTurnSlice.value;
  const withThinking = interleavePersistedThinking(list);
  const finalIds = new Set(detailFinalMsgs.value.map((msg) => msg.id));
  return withThinking.filter((msg, index) => {
    if (msg.message_type === "user_input") return false;
    if (isThinkingTrace(msg)) return stepKind(msg) !== "skip";
    const sourceIndex = list.findIndex((row) => row.id === msg.id);
    if (shouldOmitFromProcessFold(list, sourceIndex >= 0 ? sourceIndex : index, finalIds)) {
      return false;
    }
    const kind = stepKind(msg);
    if (kind === "trace" || kind === "agent") return true;
    // Superseded errors from earlier (resumed) turns remain chronologically inside
    // the process history rather than pinning to the bottom answer section.
    return kind === "error" && sourceIndex >= 0 && sourceIndex < latestTurnStart;
  });
});

const detailErrors = computed((): DisplayMessage[] => {
  if (subagentRunning.value) return [];
  return latestTurnSlice.value.latestTurn.filter((msg) => stepKind(msg) === "error");
});

watch(
  () => detailProcess.value.length,
  async (nextLen, prevLen) => {
    if (!props.open || !subagentRunning.value || nextLen <= prevLen) return;
    if (prevLen === 0 && !processOpen.value) processOpen.value = true;
    if (!processOpen.value) return;
    await nextTick();
    scrollProcessToBottom();
  },
);

const detailTask = computed((): string => {
  const first =
    firstUser.value || transcript.value.find((msg) => msg.message_type === "user_input");
  return (first?.display_content || "").trim();
});

const processDuration = computed((): string => {
  const list = mergedTranscript.value;
  const firstUserStart = parseMessageTime(firstUser.value?.created_at);
  const transcriptStart = parseMessageTime(earliestCreatedAt(list));
  const start =
    firstUserStart != null && transcriptStart != null
      ? Math.min(firstUserStart, transcriptStart)
      : (firstUserStart ?? transcriptStart);
  const end = parseMessageTime(latestCreatedAt(list));
  if (start == null || end == null || end < start) return "";
  return formatRunDuration(end - start);
});

const detailAnswer = computed((): string => {
  const fromTranscript = joinFinalResponseText(detailFinalMsgs.value);
  if (fromTranscript) return fromTranscript;
  if (subagentRunning.value) return "";
  const fallback = (props.card?.content || "").trim();
  if (/^\d+\s+subagent run\(s\)/i.test(fallback)) return "";
  return fallback;
});
</script>

<style scoped>
.subagent-detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
  flex: 1 0 auto;
  min-height: 100%;
}
.subagent-detail-task {
  box-sizing: border-box;
  display: block;
  margin: 0;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  max-height: 7.75em; /* ~4 lines at 1.55 line-height */
  overflow: hidden;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: var(--r);
  background: color-mix(in srgb, var(--muted) 3%, var(--bg));
  font: inherit;
  font-size: 12.5px;
  line-height: 1.55;
  text-align: left;
  color: var(--ink-2, var(--ink));
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  cursor: default;
}
.subagent-detail-task.clampable {
  cursor: pointer;
  /* Soft fade hints more content without a scrollbar. */
  -webkit-mask-image: linear-gradient(to bottom, #000 55%, transparent 100%);
  mask-image: linear-gradient(to bottom, #000 55%, transparent 100%);
}
.subagent-detail-task.clampable:hover {
  border-color: var(--line-strong, var(--line));
}
.subagent-detail-task.expanded {
  max-height: none;
  -webkit-mask-image: none;
  mask-image: none;
  cursor: zoom-out;
}
.subagent-detail-task:disabled {
  cursor: default;
  opacity: 1;
}
.subagent-detail-task:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 2px;
}
.subagent-detail-fold {
  margin: 0;
  min-width: 0;
  max-width: 100%;
}
.subagent-detail-answer {
  min-width: 0;
  max-width: 100%;
  overflow-x: auto;
}
.subagent-detail-md :deep(.markdown-body) {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.subagent-detail-empty {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}
.chat-load-older {
  display: flex;
  justify-content: center;
  padding: 10px 0 4px;
}
.chat-load-older-btn {
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--muted);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
}
.chat-load-older-btn:hover:not(:disabled) {
  color: var(--ink);
  border-color: var(--line-strong);
}
.chat-load-older-btn:disabled {
  cursor: default;
  opacity: 0.7;
}
.atext {
  font-size: 14px;
  line-height: 1.7;
  color: var(--ink);
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.err-text {
  color: var(--err);
}
.process-fold {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.process-sum {
  display: inline-flex;
  align-items: center;
  align-self: flex-start;
  gap: 4px;
  width: fit-content;
  max-width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
  text-align: left;
  color: var(--muted-2);
  font-size: 12.5px;
  line-height: 1.5;
}
.process-sum:hover .process-label {
  color: var(--muted);
}
.process-chev {
  display: inline-flex;
  color: var(--muted-2);
  transform: rotate(-90deg);
  transition: transform var(--dur-2) var(--ease);
}
.process-chev.open {
  transform: rotate(0deg);
}
.process-label {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font-weight: 500;
}
.process-body {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 420px;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.process-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.process-narration {
  min-width: 0;
  max-width: 100%;
  padding: 2px 0 4px;
}
.process-trace {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.process-trace.err .trace-ln .k,
.process-trace.err .trace-ln-ic,
.process-trace.err .process-step-sum .k,
.process-trace.err .process-step-sum:hover .k,
.process-trace.err .process-step-sum.is-static:hover .k {
  color: var(--err);
}
.process-step-sum {
  display: inline-flex;
  align-items: flex-start;
  align-self: flex-start;
  gap: 6px;
  width: fit-content;
  max-width: 100%;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  font: inherit;
  color: inherit;
}
.process-step-sum:hover .k {
  color: var(--text);
}
.process-step-sum.is-static {
  cursor: default;
}
.process-step-sum.is-static:hover .k {
  color: var(--muted);
}
.process-step-chev {
  display: none;
  flex: none;
  margin-top: 2px;
  color: var(--muted);
  transition: transform 0.15s ease;
  transform: rotate(-90deg);
}
.process-step-sum:hover .process-step-chev,
.process-step-sum:focus-visible .process-step-chev {
  display: inline-flex;
}
.process-step-chev.open {
  transform: rotate(0deg);
}
@media (hover: none) {
  .process-step-chev {
    display: inline-flex;
  }
}
.trace-ln {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--muted-2);
  word-break: break-word;
}
.trace-ln-ic {
  flex: none;
  margin-top: 2px;
  color: var(--muted);
}
.trace-ln .k {
  flex: none;
  font-weight: 500;
  color: var(--muted);
}
.trace-ln .v.muted {
  color: var(--muted);
  opacity: 0.85;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.trace-ln.err {
  color: var(--err);
}
.trace-ln--hist-err {
  color: var(--muted);
  font-style: italic;
}
.trace-run {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: none;
  font-size: 11px;
  font-weight: 550;
  color: var(--blue);
}
.trace-run .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--blue);
}
.trace-degraded {
  flex: none;
  padding: 0 6px;
  border: 1px dashed var(--warn-fg, #b45309);
  border-radius: var(--r-pill);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--warn-fg, #b45309);
}
.trace-body {
  margin-left: 21px;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--muted-2);
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 280px;
  overflow: auto;
}
.trace-body--thinking {
  font-family: inherit;
  font-size: 13px;
  color: var(--muted);
}
</style>
