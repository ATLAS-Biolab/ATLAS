<template>
  <article class="turn" :data-turn-key="turn.key">
    <!-- 已替换的历史（默认折叠） -->
    <div v-if="turn.superseded.length" class="superseded">
      <button type="button" class="disclosure disclosure--muted" @click="showSuperseded = !showSuperseded">
        <AtlasIcon name="i-chevron" size="xs" :class="{ open: showSuperseded }" />
        <span>{{ t("admin.drawer.supersededGroup", { n: turn.superseded.length }) }}</span>
      </button>
      <div v-if="showSuperseded" class="steps-list">
        <div v-for="step in turn.superseded" :key="step.msg.id" class="step-item is-superseded">
          <button
            type="button"
            class="step-row"
            :class="{ expanded: expandedSteps.has(step.msg.id) }"
            :aria-expanded="expandedSteps.has(step.msg.id)"
            @click="toggleStep(step.msg)"
          >
            <span class="step-label" :class="stepLabelClass(step)">{{ step.label }}</span>
            <span v-if="step.summary" class="step-summary">{{ step.summary }}</span>
            <span class="step-tail">
              <span v-if="step.timeText" class="step-time">{{ step.timeText }}</span>
              <AtlasIcon name="i-chevron" size="xs" class="step-chev" :class="{ open: expandedSteps.has(step.msg.id) }" />
            </span>
          </button>
          <div v-if="expandedSteps.has(step.msg.id)" class="step-detail">
            <SessionMessageDetail
              :msg="resolvedMsg(step.msg)"
              :loading="detailState(step.msg.id)?.loading"
              :error="detailState(step.msg.id)?.error"
              :subagent-runs="subagentRuns"
              :parent-session-id="parentSessionId"
              inline
              @open-session="(id) => emit('open-session', id)"
              @nav-back="emit('nav-back')"
              @retry="emit('load-detail', step.msg, true)"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- 用户提问（默认完整展示） -->
    <div v-if="turn.userMsg" class="qa-block">
      <div class="qa-head">
        <span class="qa-role qa-role--user">{{ t("common.user") }}</span>
        <span class="qa-time">{{ formatTime(turn.userMsg.created_at) }}</span>
        <span v-if="!hasMore && turn.turnNumber > 0" class="qa-index">#{{ turn.turnNumber }}</span>
      </div>
      <div class="qa-body">
        <CollapsibleText
          :key="turn.userMsg.id"
          :content="sanitizeText(userBody || t('admin.drawer.emptyContent'))"
          :limit="1200"
          :default-expanded="userBody.length <= 1200"
          :markdown="looksLikeMarkdown(userBody)"
          :prose="!looksLikeMarkdown(userBody)"
          :muted="!userBody"
        />
        <button
          v-if="needsFullLoad(turn.userMsg)"
          type="button"
          class="inline-link"
          :disabled="detailState(turn.userMsg.id)?.loading"
          @click="emit('load-detail', turn.userMsg)"
        >
          {{ detailState(turn.userMsg.id)?.loading ? t("common.loading") : t("admin.drawer.loadFullContent") }}
        </button>
        <p v-if="detailState(turn.userMsg.id)?.error" class="inline-err">
          {{ detailState(turn.userMsg.id)?.error }}
          <button type="button" class="inline-link" @click="emit('load-detail', turn.userMsg, true)">
            {{ t("common.retry") }}
          </button>
        </p>
        <div v-if="turn.userMsg.has_images" class="images-hint">
          <button type="button" class="disclosure disclosure--muted" @click="toggleImages(turn.userMsg)">
            <AtlasIcon name="i-image" size="xs" />
            <span>{{ t("admin.drawer.attachmentsImages", { n: turn.userMsg.image_count || 1 }) }}</span>
          </button>
          <div v-if="showImages" class="image-detail">
            <span v-if="detailState(turn.userMsg.id)?.loading" class="muted-sm">{{ t("common.loading") }}</span>
            <ul v-else-if="!detailState(turn.userMsg.id)?.error" class="image-list">
              <li v-for="(img, idx) in imagePartsOf(turn.userMsg)" :key="img.path || img.sha256 || idx">
                {{ img.display_name || img.path || t("admin.drawer.imageFallback") }}
                <span v-if="img.mime_type" class="muted-sm">· {{ img.mime_type }}</span>
              </li>
            </ul>
          </div>
        </div>
      </div>
    </div>

    <!-- 执行过程（默认折叠，无论是否已产出最终回复） -->
    <div v-if="turn.steps.length" class="process">
      <button type="button" class="process-toggle" :aria-expanded="processOpen" @click="processOpen = !processOpen">
        <AtlasIcon name="i-chevron" size="xs" :class="{ open: processOpen }" />
        <span>{{ processSummaryText }}</span>
        <span v-if="showRunDot(turn.run)" class="state-dot" :data-tone="activityTone(turn.run?.state)" />
      </button>

      <div v-if="processOpen" class="steps-list">
        <div v-for="step in turn.steps" :key="step.msg.id" class="step-item">
          <div
            v-if="step.links.length === 1"
            class="step-row-wrap"
            :class="{ expanded: expandedSteps.has(step.msg.id) }"
          >
            <button type="button" class="step-trigger step-trigger--head" @click="toggleStep(step.msg)">
              <span class="step-label" :class="stepLabelClass(step)">{{ step.label }}</span>
            </button>
            <button
              type="button"
              class="step-subagent-inline"
              @click="emit('open-session', step.links[0]!.session_id)"
            >
              <span class="state-dot" :data-tone="activityTone(step.links[0]!.state)" />
              <span class="subagent-name">{{ step.links[0]!.agent_id }}</span>
              <span v-if="step.links[0]!.meta" class="subagent-meta">{{ step.links[0]!.meta }}</span>
              <AtlasIcon name="i-arrow-ur" size="xs" class="subagent-arrow" />
            </button>
            <button
              type="button"
              class="step-trigger step-trigger--tail"
              :aria-label="step.label"
              :aria-expanded="expandedSteps.has(step.msg.id)"
              @click="toggleStep(step.msg)"
            >
              <span v-if="step.metricText" class="step-metric">{{ step.metricText }}</span>
              <AtlasIcon name="i-chevron" size="xs" class="step-chev" :class="{ open: expandedSteps.has(step.msg.id) }" />
            </button>
          </div>

          <button
            v-else
            type="button"
            class="step-row"
            :class="{ expanded: expandedSteps.has(step.msg.id) }"
            :aria-expanded="expandedSteps.has(step.msg.id)"
            @click="toggleStep(step.msg)"
          >
            <span class="step-label" :class="stepLabelClass(step)">{{ step.label }}</span>
            <span v-if="step.summary" class="step-summary">{{ step.summary }}</span>
            <span class="step-tail">
              <span v-if="step.metricText" class="step-metric">{{ step.metricText }}</span>
              <AtlasIcon name="i-chevron" size="xs" class="step-chev" :class="{ open: expandedSteps.has(step.msg.id) }" />
            </span>
          </button>

          <div v-if="step.links.length > 1" class="subagent-list">
            <button
              v-for="link in step.links"
              :key="link.run_id"
              type="button"
              class="subagent-chip"
              @click="emit('open-session', link.session_id)"
            >
              <span class="state-dot" :data-tone="activityTone(link.state)" />
              <span class="subagent-name">{{ link.agent_id }}</span>
              <span v-if="link.meta" class="subagent-meta">{{ link.meta }}</span>
              <AtlasIcon name="i-arrow-ur" size="xs" class="subagent-arrow" />
            </button>
          </div>

          <div v-if="expandedSteps.has(step.msg.id)" class="step-detail">
            <SessionMessageDetail
              :msg="resolvedMsg(step.msg)"
              :loading="detailState(step.msg.id)?.loading"
              :error="detailState(step.msg.id)?.error"
              :subagent-runs="subagentRuns"
              :parent-session-id="parentSessionId"
              inline
              @open-session="(id) => emit('open-session', id)"
              @nav-back="emit('nav-back')"
              @retry="emit('load-detail', step.msg, true)"
            />
          </div>
        </div>
      </div>
    </div>

    <!-- 最终回答（默认完整展示） -->
    <div v-if="turn.finalReply" class="qa-block">
      <div class="qa-head">
        <span class="qa-role qa-role--reply">{{ t("admin.drawer.finalReply") }}</span>
        <span class="qa-time">{{ formatTime(turn.finalReply.created_at) }}</span>
      </div>

      <div v-if="turn.finalReply.has_reasoning" class="reply-thinking">
        <button type="button" class="disclosure disclosure--muted" @click="toggleThinking(turn.finalReply)">
          <AtlasIcon name="i-chevron" size="xs" :class="{ open: showThinking }" />
          <span>{{ t("admin.drawer.thinkingProcess") }}</span>
        </button>
        <div v-if="showThinking" class="thinking-body">
          <span v-if="detailState(turn.finalReply.id)?.loading" class="muted-sm">{{ t("common.loading") }}</span>
          <p v-else-if="detailState(turn.finalReply.id)?.error" class="inline-err">
            {{ detailState(turn.finalReply.id)?.error }}
            <button type="button" class="inline-link" @click="emit('load-detail', turn.finalReply, true)">
              {{ t("common.retry") }}
            </button>
          </p>
          <CollapsibleText
            v-else-if="reasoningText"
            :key="`${turn.finalReply.id}:r`"
            :content="sanitizeText(reasoningText)"
            :markdown="false"
            :limit="4000"
            :default-expanded="true"
          />
        </div>
      </div>

      <div class="qa-body">
        <CollapsibleText
          :key="turn.finalReply.id"
          :content="sanitizeText(replyBody || t('admin.drawer.emptyContent'))"
          :limit="2400"
          :default-expanded="replyBody.length <= 2400"
          :muted="!replyBody"
        />
        <button
          v-if="needsFullLoad(turn.finalReply)"
          type="button"
          class="inline-link"
          :disabled="detailState(turn.finalReply.id)?.loading"
          @click="emit('load-detail', turn.finalReply)"
        >
          {{ detailState(turn.finalReply.id)?.loading ? t("common.loading") : t("admin.drawer.loadFullContent") }}
        </button>
        <p v-if="!showThinking && !showMeta && detailState(turn.finalReply.id)?.error" class="inline-err">
          {{ detailState(turn.finalReply.id)?.error }}
          <button type="button" class="inline-link" @click="emit('load-detail', turn.finalReply, true)">
            {{ t("common.retry") }}
          </button>
        </p>
      </div>

      <!-- 底部技术信息 + 时间与模型一行 -->
      <div class="turn-footer">
        <button type="button" class="disclosure disclosure--muted" @click="toggleMeta(turn.finalReply)">
          <AtlasIcon name="i-chevron" size="xs" :class="{ open: showMeta }" />
          <span>{{ t("admin.drawer.techInfo") }}</span>
        </button>
        <div v-if="showMeta" class="footer-meta-body">
          <SessionMessageDetail
            :msg="resolvedMsg(turn.finalReply)"
            :loading="detailState(turn.finalReply.id)?.loading"
            :error="detailState(turn.finalReply.id)?.error"
            :parent-session-id="parentSessionId"
            inline
            meta-only
            @nav-back="emit('nav-back')"
            @retry="emit('load-detail', turn.finalReply, true)"
          />
        </div>
        <div v-if="replyTelemetry.length" class="telemetry-line">
          <template v-for="(item, idx) in replyTelemetry" :key="item.key">
            <span v-if="idx > 0" class="sep" aria-hidden="true">·</span>
            <span :class="{ 'err-text': item.isError }">{{ item.label }}</span>
          </template>
        </div>
      </div>
    </div>

    <p v-else-if="turn.userMsg" class="no-reply" :class="{ 'is-err': turn.run && activityTone(turn.run.state) === 'err' }">
      <span v-if="showRunDot(turn.run)" class="state-dot" :data-tone="activityTone(turn.run?.state)" />
      <span>{{ noReplyText }}</span>
    </p>
  </article>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type {
  AdminMessageDetailState,
  AdminMessagePart,
  AdminMessageRow,
  AdminRunRow,
} from "@/composables/useAdminMonitoring";
import { t } from "@/i18n";
import { formatTimeOfDay } from "@/lib/formatTime";
import CollapsibleText from "./CollapsibleText.vue";
import SessionMessageDetail from "./SessionMessageDetail.vue";
import {
  activityLabel,
  activityTone,
  formatRunMeta,
  looksLikeMarkdown,
  messageTelemetry,
  sanitizeText,
  type StepViewModel,
  type TurnViewModel,
} from "./sessionHistory";

const props = defineProps<{
  turn: TurnViewModel;
  subagentRuns: AdminRunRow[];
  detailsById: Record<string, AdminMessageDetailState>;
  hasMore: boolean;
  parentSessionId: string | null;
}>();

const emit = defineEmits<{
  "open-session": [sessionId: string];
  "nav-back": [];
  "load-detail": [msg: AdminMessageRow, force?: boolean];
}>();

const processOpen = ref(false);
const expandedSteps = ref<Set<string>>(new Set());
const showSuperseded = ref(false);
const showThinking = ref(false);
const showMeta = ref(false);
const showImages = ref(false);

const detailState = (id: string) => props.detailsById[id];
const resolvedMsg = (msg: AdminMessageRow) => props.detailsById[msg.id]?.msg ?? msg;

function messageBody(msg: AdminMessageRow | null): string {
  if (!msg) return "";
  const full = resolvedMsg(msg);
  if (full.content) return String(full.content);
  if (full.display_content) return String(full.display_content);
  return full.content_omitted && !full.hydrated && full.preview ? String(full.preview) : "";
}

const userBody = computed(() => messageBody(props.turn.userMsg));
const replyBody = computed(() => messageBody(props.turn.finalReply));

const reasoningText = computed(() => {
  const msg = props.turn.finalReply;
  if (!msg) return "";
  const full = resolvedMsg(msg);
  if (typeof full.reasoning_content === "string" && full.reasoning_content.trim()) {
    return full.reasoning_content;
  }
  const meta = full.metadata?.["reasoning_content"];
  return typeof meta === "string" && meta.trim() ? meta : "";
});

const replyTelemetry = computed(() =>
  props.turn.finalReply ? messageTelemetry(resolvedMsg(props.turn.finalReply)) : [],
);

const processSummaryText = computed(() => {
  const label = props.turn.userMsg ? t("admin.drawer.processLabel") : t("admin.drawer.preamble");
  const parts = [label, t("admin.drawer.processSteps", { n: props.turn.steps.length })];
  if (props.turn.subagentCount > 0) {
    parts.push(t("admin.drawer.processSubagents", { n: props.turn.subagentCount }));
  }
  if (props.turn.durationText) parts.push(props.turn.durationText);
  return parts.join(" · ");
});

const noReplyText = computed(() => {
  const run = props.turn.run;
  if (!run) return t("admin.drawer.noFinalReply");
  return formatRunMeta(run, { includeReason: true }) || activityLabel(run.state) || t("admin.drawer.noFinalReply");
});

const needsFullLoad = (msg: AdminMessageRow) => {
  const full = resolvedMsg(msg);
  return Boolean(full.content_omitted && !full.hydrated);
};

const imagePartsOf = (msg: AdminMessageRow): AdminMessagePart[] =>
  (resolvedMsg(msg).content_parts || []).filter((p) => p.type === "image");

const showRunDot = (run: AdminRunRow | null) => {
  if (!run) return false;
  const tone = activityTone(run.state);
  return tone === "err" || tone === "run" || tone === "warn";
};

const formatTime = (iso: string) => (iso ? formatTimeOfDay(iso) || "" : "");

function stepLabelClass(step: StepViewModel): Record<string, boolean> {
  return {
    "is-tool": step.kind === "tool",
    "is-muted": step.kind === "assistant" || step.kind === "wait" || step.kind === "compaction",
    "is-user": step.kind === "user",
    "is-err": Boolean(step.msg.is_error),
  };
}

function toggleStep(msg: AdminMessageRow) {
  const next = new Set(expandedSteps.value);
  const opening = !next.has(msg.id);
  if (opening) next.add(msg.id);
  else next.delete(msg.id);
  expandedSteps.value = next;
  if (opening) emit("load-detail", msg);
}

function toggleThinking(msg: AdminMessageRow) {
  showThinking.value = !showThinking.value;
  if (showThinking.value) emit("load-detail", msg);
}

function toggleMeta(msg: AdminMessageRow) {
  showMeta.value = !showMeta.value;
  if (showMeta.value) emit("load-detail", msg);
}

function toggleImages(msg: AdminMessageRow) {
  showImages.value = !showImages.value;
  if (showImages.value) emit("load-detail", msg);
}
</script>

<style scoped>
@import "./monitoringBadges.css";

.turn {
  display: flex;
  flex-direction: column;
  gap: 14px;
  scroll-margin-top: 16px;
}
.qa-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}
.qa-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.qa-role {
  font-size: 12.5px;
  font-weight: 600;
}
.qa-role--user { color: var(--blue); }
.qa-role--reply { color: var(--ok); }
.qa-time,
.qa-index {
  font-size: 11.5px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.qa-index { margin-left: auto; }
.qa-body { min-width: 0; }
.inline-link {
  margin-top: 6px;
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 12.5px;
  color: var(--blue);
  cursor: pointer;
}
.inline-link:hover:not(:disabled) {
  text-decoration: underline;
  text-underline-offset: 3px;
}
.inline-link:disabled { opacity: 0.5; cursor: default; }
.inline-err {
  margin: 6px 0 0;
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  color: var(--err);
}
.inline-err .inline-link { margin-top: 0; font-size: 12px; }
.images-hint { margin-top: 6px; }
.image-detail { margin-top: 4px; padding-left: 16px; }
.image-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12.5px;
  color: var(--ink-2);
}
.process {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.process-toggle {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 10px 0 8px;
  margin-left: -8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition: background-color 110ms ease, color 110ms ease;
}
.process-toggle:hover { background: var(--surface-2); color: var(--ink); }
.process-toggle :deep(.ico),
.disclosure :deep(.ico),
.step-chev {
  flex: none;
  color: var(--muted-2);
  transition: transform 140ms ease;
}
.process-toggle :deep(.ico.open),
.disclosure :deep(.ico.open),
.step-chev.open { transform: rotate(180deg); }
.steps-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding-left: 8px;
}
.step-item { min-width: 0; }
.step-item.is-superseded { opacity: 0.6; }
.step-row,
.step-row-wrap {
  width: calc(100% + 20px);
  box-sizing: border-box;
  margin-left: -10px;
  padding: 0 10px;
  min-height: 30px;
  display: flex;
  align-items: center;
  gap: 10px;
  border: 0;
  background: transparent;
  border-radius: 7px;
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  transition: background-color 110ms ease;
}
.step-row { cursor: pointer; padding-top: 5px; padding-bottom: 5px; }
.step-row:hover,
.step-row.expanded,
.step-row-wrap:hover,
.step-row-wrap.expanded { background: var(--surface-2); }
.step-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  padding: 5px 0;
  font: inherit;
  color: inherit;
  cursor: pointer;
}
.step-trigger--head { flex: none; }
.step-trigger--tail { flex: 1; min-width: 24px; justify-content: flex-end; }
.step-tail {
  margin-left: auto;
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.step-label { flex: none; font-weight: 500; color: var(--ink); }
.step-label.is-tool { font-family: var(--mono), ui-monospace, monospace; font-size: 12px; color: var(--ink); }
.step-label.is-muted { color: var(--muted); }
.step-label.is-user { color: var(--blue); }
.step-label.is-err { color: var(--err); }
.step-summary {
  flex: 1;
  min-width: 0;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.step-metric,
.step-time {
  flex: none;
  font-size: 11.5px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.step-subagent-inline,
.subagent-chip {
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 0;
  background: transparent;
  padding: 4px 6px;
  margin: 0 -6px;
  border-radius: 6px;
  font: inherit;
  font-size: 12px;
  color: var(--ink-2);
  cursor: pointer;
  white-space: nowrap;
}
.step-subagent-inline:hover { color: var(--ink); }
.step-subagent-inline:hover .subagent-name { text-decoration: underline; text-underline-offset: 3px; }
.subagent-chip:hover { background: var(--surface-2); color: var(--ink); }
.subagent-list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  margin-top: 2px;
  padding-left: 12px;
}
.subagent-name {
  font-weight: 500;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.subagent-meta {
  flex: none;
  font-size: 11.5px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.subagent-arrow {
  flex: none;
  color: var(--muted-2);
  opacity: 0;
  transition: opacity 110ms ease;
}
.step-subagent-inline:hover .subagent-arrow,
.subagent-chip:hover .subagent-arrow { opacity: 0.85; }
.step-detail { margin: 4px 0 8px; }
.reply-thinking { margin: 2px 0; }
.thinking-body { margin-top: 8px; }
.turn-footer {
  margin-top: 4px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}
.footer-meta-body { width: 100%; margin-top: 2px; }
.telemetry-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  font-size: 12px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.sep { color: var(--muted-2); }
.err-text { color: var(--err); font-weight: 500; }
.disclosure {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 0;
  background: transparent;
  padding: 2px 0;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
  cursor: pointer;
}
.disclosure--muted { font-size: 12px; color: var(--muted); }
.disclosure:hover { color: var(--ink); }
.muted-sm { font-size: 12px; color: var(--muted-2); }
.no-reply {
  margin: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--muted);
}
.no-reply.is-err { color: var(--err); }
</style>
