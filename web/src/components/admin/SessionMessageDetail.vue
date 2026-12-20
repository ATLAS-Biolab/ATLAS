<template>
  <section v-if="msg" class="detail" :class="{ 'is-inline': inline }">
    <div class="detail-scroll">
        <div v-if="loading && !msg.hydrated" class="inline-state muted">
          {{ t("common.loading") }}
        </div>
        <div v-else-if="error" class="inline-state err">
          <span>{{ error }}</span>
          <button type="button" class="retry-btn" @click="emit('retry')">
            {{ t("common.retry") }}
          </button>
        </div>

        <template v-if="msg.hydrated || (!loading && !error)">
          <template v-if="!metaOnly">
          <!-- 用户输入（含内部注入 user_input） -->
          <section v-if="msg.message_type === 'user_input'" class="section">
            <CollapsibleText
              :key="msg.id"
              :content="sanitizeText(bodyText || t('admin.drawer.emptyContent'))"
              :default-expanded="!msg.internal_kind"
              :markdown="!msg.internal_kind && looksLikeMarkdown(bodyText)"
              :prose="!msg.internal_kind && !looksLikeMarkdown(bodyText)"
            />
          </section>

          <!-- 助手回复 -->
          <template v-else-if="msg.message_type === 'assistant_response'">
            <p v-if="isSubagentWait(msg)" class="hint">{{ t("admin.drawer.subagentWaitHint") }}</p>
            <section v-if="reasoningText" class="section">
              <button type="button" class="disclosure" @click="showThinking = !showThinking">
                <AtlasIcon name="i-chevron" size="xs" :class="{ open: showThinking }" />
                <span>{{ t("admin.drawer.thinkingProcess") }}</span>
                <span class="count-hint">{{ formatCount(reasoningText.length) }}</span>
              </button>
              <div v-if="showThinking" class="thinking-body">
                <CollapsibleText
                  :key="`${msg.id}:reasoning`"
                  :content="sanitizeText(reasoningText)"
                  :markdown="false"
                  :limit="4000"
                  :default-expanded="true"
                />
              </div>
            </section>

            <section v-if="msg.content" class="section">
              <CollapsibleText
                :key="msg.id"
                :content="sanitizeText(msg.content)"
                :default-expanded="true"
                :limit="4000"
              />
            </section>
            <p v-else-if="assistantIsEmpty" class="hint">{{ t("admin.drawer.emptyContent") }}</p>
          </template>

          <!-- 其它（compaction_summary / vision_analysis / system） -->
          <section
            v-else-if="msg.message_type !== 'tool_call' && msg.message_type !== 'tool_result'"
            class="section"
          >
            <CollapsibleText
              :key="msg.id"
              :content="sanitizeText(bodyText || t('admin.drawer.emptyContent'))"
              :limit="1200"
              :default-expanded="bodyText.length <= 1200"
            />
          </section>

          <!-- 共享段：工具参数（tool_call / tool_result） -->
          <template v-if="msg.message_type === 'tool_call' || msg.message_type === 'tool_result'">
            <section v-if="parsedParams?.length" class="section">
              <h3 class="section-title">{{ t("admin.drawer.callParams") }}</h3>
              <dl class="param-list">
                <template v-for="p in parsedParams" :key="p.key">
                  <dt>{{ p.key }}</dt>
                  <dd>{{ p.value }}</dd>
                </template>
              </dl>
            </section>
            <section v-else-if="rawToolParams && rawToolParams !== '{}'" class="section">
              <h3 class="section-title">{{ t("admin.drawer.rawParams") }}</h3>
              <pre class="code">{{ formatJson(rawToolParams) }}</pre>
            </section>
          </template>

          <!-- 共享段：函数调用（assistant_response / tool_call） -->
          <section
            v-if="
              (msg.message_type === 'assistant_response' || msg.message_type === 'tool_call') &&
              msg.tool_calls?.length
            "
            class="section"
          >
            <h3 class="section-title">
              {{ t("admin.drawer.functionCalls", { n: msg.tool_calls.length }) }}
            </h3>
            <div class="call-list">
              <div v-for="(tc, i) in msg.tool_calls" :key="i" class="call-item">
                <button type="button" class="disclosure" @click="toggleToolCall(i)">
                  <AtlasIcon
                    name="i-chevron"
                    size="xs"
                    :class="{ open: isToolCallExpanded(i, msg.tool_calls.length) }"
                  />
                  <span class="call-name">{{ toolCallName(tc) }}</span>
                </button>
                <pre v-if="isToolCallExpanded(i, msg.tool_calls.length)" class="code call-code">{{
                  formatJson(toolCallArgs(tc) || t("admin.drawer.noParams"))
                }}</pre>
              </div>
            </div>
          </section>

          <!-- 共享段：子代理链接 -->
          <section v-if="enrichedLinks.length" class="section">
            <h3 class="section-title">{{ t("admin.drawer.subagentLinks") }}</h3>
            <div class="link-list">
              <button
                v-for="link in enrichedLinks"
                :key="link.run_id"
                type="button"
                class="subagent-row"
                @click="emit('open-session', link.session_id)"
              >
                <span class="state-dot" :data-tone="activityTone(link.state)" />
                <span class="subagent-name">{{ link.agent_id }}</span>
                <span v-if="link.meta" class="subagent-meta">{{ link.meta }}</span>
                <span class="subagent-id mono">{{ link.session_id }}</span>
              </button>
            </div>
          </section>

          <!-- 工具输出 -->
          <template v-if="msg.message_type === 'tool_result'">
            <section v-if="isSubagentCall(msg) && subagentOutput" class="section">
              <h3 class="section-title">{{ t("admin.drawer.subagentOutput") }}</h3>
              <CollapsibleText
                :key="`${msg.id}:subout`"
                :content="sanitizeText(subagentOutput)"
                :limit="1500"
                :default-expanded="false"
              />
            </section>
            <section v-else class="section">
              <h3 class="section-title">{{ t("admin.drawer.toolResult") }}</h3>
              <CollapsibleText
                :key="msg.id"
                :content="sanitizeText(formattedToolOutput || t('admin.drawer.emptyContent'))"
                :markdown="looksLikeMarkdown(toolOutputText)"
                :limit="800"
                :default-expanded="formattedToolOutput.length <= 800"
              />
            </section>
          </template>

          <!-- 助手展示文案（与正文不同时） -->
          <section
            v-if="
              msg.message_type === 'assistant_response' &&
              msg.display_content &&
              msg.display_content !== msg.content &&
              !msg.content_omitted
            "
            class="section"
          >
            <h3 class="section-title">{{ t("admin.drawer.displayContent") }}</h3>
            <CollapsibleText
              :key="`${msg.id}:disp`"
              :content="sanitizeText(msg.display_content)"
              :default-expanded="false"
              :muted="true"
            />
          </section>

          <!-- 图片附件 -->
          <section v-if="imageParts.length" class="section">
            <h3 class="section-title">
              {{ t("admin.drawer.attachmentsImages", { n: imageParts.length }) }}
            </h3>
            <ul class="image-list">
              <li
                v-for="(img, idx) in imageParts"
                :key="img.path || img.sha256 || idx"
                class="image-item"
              >
                <AtlasIcon name="i-image" size="sm" />
                <span class="image-name">
                  {{ img.display_name || img.path || t("admin.drawer.imageFallback") }}
                </span>
                <span class="image-meta">
                  {{
                    [img.mime_type, img.width && img.height ? `${img.width}×${img.height}` : ""]
                      .filter(Boolean)
                      .join(" · ")
                  }}
                </span>
              </li>
            </ul>
          </section>
          </template>

          <!-- 技术信息（默认折叠） -->
          <section class="section meta-section" :class="{ 'is-bare': metaOnly }">
            <button v-if="!metaOnly" type="button" class="disclosure" @click="showMeta = !showMeta">
              <AtlasIcon name="i-chevron" size="xs" :class="{ open: showMeta }" />
              <span>{{ t("admin.drawer.techInfo") }}</span>
            </button>
            <div v-if="showMeta || metaOnly" class="meta-body">
              <dl class="param-list param-list--compact">
                <template v-for="attr in techAttrs" :key="attr.label">
                  <dt>{{ attr.label }}</dt>
                  <dd :class="{ mono: attr.mono }">{{ attr.value }}</dd>
                </template>
              </dl>
              <div v-if="parentSessionId" class="meta-sub">
                <div class="section-title">{{ t("admin.drawer.parentSession") }}</div>
                <button type="button" class="plain-link mono" @click="emit('nav-back')">
                  {{ parentSessionId }}
                </button>
              </div>
              <div class="meta-sub">
                <div class="section-title">{{ t("admin.drawer.metadata") }}</div>
                <pre class="code">{{ formattedMetadata }}</pre>
              </div>
            </div>
            <div v-if="telemetryItems.length && !metaOnly" class="telemetry-line">
              <template v-for="(item, idx) in telemetryItems" :key="item.key">
                <span v-if="idx > 0" class="sep" aria-hidden="true">·</span>
                <span :class="{ 'err-label': item.isError }">{{ item.label }}</span>
              </template>
            </div>
          </section>
        </template>
      </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type { AdminMessageRow, AdminRunRow } from "@/composables/useAdminMonitoring";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";
import { formatDateTime } from "@/lib/formatTime";
import CollapsibleText from "./CollapsibleText.vue";
import {
  activityTone,
  enrichSubagentLinks,
  formatLatencyMs,
  formatUsageBreakdown,
  isSubagentCall,
  isSubagentWait,
  looksLikeMarkdown,
  messageTelemetry,
  sanitizeText,
  stepDurationMs,
  stepUsage,
} from "./sessionHistory";

const props = withDefaults(
  defineProps<{
    msg: AdminMessageRow | null;
    subagentRuns?: AdminRunRow[];
    loading?: boolean;
    error?: string;
    parentSessionId?: string | null;
    inline?: boolean;
    metaOnly?: boolean;
  }>(),
  {
    subagentRuns: () => [],
    loading: false,
    error: "",
    parentSessionId: null,
    inline: false,
    metaOnly: false,
  },
);

const emit = defineEmits<{
  "open-session": [sessionId: string];
  "nav-back": [];
  retry: [];
}>();

const showMeta = ref(false);
const showThinking = ref(false);
const toolCallOverrides = ref<Map<number, boolean>>(new Map());

const reasoningText = computed(() => {
  const msg = props.msg;
  if (!msg) return "";
  if (typeof msg.reasoning_content === "string" && msg.reasoning_content.trim()) {
    return msg.reasoning_content;
  }
  const metaReasoning = msg.metadata?.["reasoning_content"];
  return typeof metaReasoning === "string" && metaReasoning.trim() ? metaReasoning : "";
});

const bodyText = computed(() => String(props.msg?.content || props.msg?.display_content || ""));
const toolOutputText = computed(() =>
  String(props.msg?.tool_result || props.msg?.content || props.msg?.display_content || ""),
);
const formattedToolOutput = computed(() => formatJson(toolOutputText.value));

const isReasoningOnly = computed(
  () =>
    props.msg?.message_type === "assistant_response" &&
    Boolean(reasoningText.value) &&
    !props.msg.content &&
    !props.msg.tool_calls?.length,
);

const assistantIsEmpty = computed(
  () =>
    props.msg?.message_type === "assistant_response" &&
    !reasoningText.value &&
    !props.msg.content &&
    !props.msg.tool_calls?.length &&
    !props.msg.display_content,
);

watch(
  [() => props.msg?.id, isReasoningOnly],
  ([nextId, reasoningOnly], prev) => {
    const prevId = prev?.[0];
    if (nextId !== prevId) {
      showMeta.value = false;
      toolCallOverrides.value = new Map();
      showThinking.value = reasoningOnly;
    } else if (reasoningOnly) {
      showThinking.value = true;
    }
  },
  { immediate: true },
);

const rawToolParams = computed<string | null>(() => {
  const msg = props.msg;
  if (!msg) return null;
  if (msg.tool_params) return msg.tool_params;
  const data = msg.metadata?.["data"];
  if (data && typeof data === "object" && (data as Record<string, unknown>)["tool_params"] != null) {
    try {
      return JSON.stringify((data as Record<string, unknown>)["tool_params"]);
    } catch {
      return null;
    }
  }
  return null;
});

const parsedParams = computed(() => {
  const raw = rawToolParams.value;
  if (!raw) return null;
  try {
    const obj = JSON.parse(raw);
    if (typeof obj !== "object" || obj === null || Array.isArray(obj)) return null;
    return Object.entries(obj).map(([key, v]) => ({
      key,
      value: typeof v === "string" ? v : JSON.stringify(v, null, 2),
    }));
  } catch {
    return null;
  }
});

const imageParts = computed(() =>
  (props.msg?.content_parts || []).filter((part) => part.type === "image"),
);

const subagentRunMap = computed(() => {
  const map = new Map<string, AdminRunRow>();
  for (const run of props.subagentRuns) map.set(run.run_id, run);
  return map;
});

const enrichedLinks = computed(() =>
  props.msg ? enrichSubagentLinks(props.msg, subagentRunMap.value, { includeReason: true }) : [],
);

const subagentOutput = computed<string | null>(() => {
  const msg = props.msg;
  if (!msg || !isSubagentCall(msg) || msg.message_type !== "tool_result") return null;
  const raw = msg.tool_result || msg.content;
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed) && typeof parsed === "object" && parsed !== null) {
      if (parsed.output || parsed.summary) return String(parsed.output ?? parsed.summary);
    }
    if (Array.isArray(parsed)) {
      const blocks = parsed
        .filter(
          (r): r is Record<string, unknown> =>
            typeof r === "object" && r !== null && ("output" in r || "summary" in r),
        )
        .map(
          (r) =>
            `### ${String(r["agent_id"] || r["run_id"] || "")}\n${String(r["output"] ?? r["summary"] ?? "")}`,
        );
      return blocks.length ? blocks.join("\n\n---\n\n") : null;
    }
  } catch {
    return raw;
  }
  return null;
});

const durationText = computed(() => (props.msg ? formatLatencyMs(stepDurationMs(props.msg)) : ""));
const usageSummaryText = computed(() =>
  props.msg ? formatUsageBreakdown(stepUsage(props.msg)) : "",
);

const telemetryItems = computed(() => (props.msg ? messageTelemetry(props.msg) : []));

const techAttrs = computed(() => {
  const msg = props.msg;
  if (!msg) return [];
  return [
    { label: t("admin.drawer.attrId"), value: msg.id, mono: true },
    { label: t("admin.drawer.attrType"), value: msg.message_type },
    { label: t("admin.drawer.attrIndex"), value: String(msg.message_index) },
    { label: t("admin.drawer.attrLlmSeq"), value: msg.llm_call_seq ? String(msg.llm_call_seq) : "—" },
    { label: t("admin.drawer.attrLlmMode"), value: msg.llm_mode || "—" },
    { label: t("admin.drawer.attrModelId"), value: modelId(msg) || "—" },
    { label: t("admin.drawer.attrFinishReason"), value: finishReason(msg) || "—" },
    { label: t("admin.drawer.attrDuration"), value: durationText.value || "—" },
    { label: t("admin.drawer.attrTokens"), value: usageSummaryText.value || "—" },
    { label: t("admin.drawer.toolName"), value: msg.tool_name || "—" },
    { label: t("admin.drawer.attrToolCallId"), value: msg.tool_call_id || "—", mono: true },
    { label: t("admin.drawer.attrDisplayStyle"), value: msg.display_style || "—" },
    { label: t("admin.drawer.attrOriginalRole"), value: msg.original_role || "—" },
    { label: t("admin.drawer.attrIsError"), value: msg.is_error ? t("common.yes") : t("common.no") },
    { label: t("admin.monitoring.colCreated"), value: formatDate(msg.created_at) },
  ];
});

const formattedMetadata = computed(() => {
  try {
    return JSON.stringify(props.msg?.metadata ?? {}, null, 2);
  } catch {
    return String(props.msg?.metadata ?? "{}");
  }
});

function isToolCallExpanded(index: number, total: number): boolean {
  const override = toolCallOverrides.value.get(index);
  return override !== undefined ? override : total === 1;
}

function toggleToolCall(index: number) {
  const next = new Map(toolCallOverrides.value);
  next.set(index, !isToolCallExpanded(index, props.msg?.tool_calls?.length ?? 0));
  toolCallOverrides.value = next;
}

function toolCallName(tc: Record<string, unknown>): string {
  const fn = tc.function as { name?: string } | undefined;
  return fn?.name || (typeof tc.name === "string" ? tc.name : "call");
}

function toolCallArgs(tc: Record<string, unknown>): string | null {
  const fn = tc.function as { arguments?: unknown } | undefined;
  const raw = fn?.arguments ?? tc.arguments;
  if (raw == null) return null;
  if (typeof raw === "string") return raw;
  try {
    return JSON.stringify(raw, null, 2);
  } catch {
    return null;
  }
}

function formatJson(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return raw;
  try {
    return JSON.stringify(JSON.parse(trimmed), null, 2);
  } catch {
    return raw;
  }
}

function finishReason(msg: AdminMessageRow): string | null {
  const fr = (msg.metadata as Record<string, unknown> | null)?.["finish_reason"];
  return typeof fr === "string" && fr ? fr : null;
}

function modelId(msg: AdminMessageRow): string | null {
  const m = msg.metadata as Record<string, unknown> | null;
  const mid = m?.["model_id"] ?? m?.["vision_model_id"];
  return typeof mid === "string" && mid ? mid : null;
}

function formatDate(iso: string): string {
  return iso ? formatDateTime(iso) || iso : "—";
}
</script>

<style scoped>
@import "./monitoringBadges.css";

.detail {
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg);
}
.detail.is-inline {
  background: var(--surface, var(--bg-soft));
  border-radius: var(--r, 10px);
}
.err-label {
  font-weight: 500;
  color: var(--err);
}
.detail-scroll {
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 16px 20px 32px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.detail.is-inline .detail-scroll {
  overflow: visible;
  padding: 12px 14px 14px;
  gap: 14px;
}
.telemetry-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin-top: 8px;
  font-size: 12px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.sep {
  color: var(--muted-2);
}
.inline-state {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12.5px;
  padding: 8px 12px;
  border-radius: var(--r-sm, 7px);
  background: var(--surface-2);
}
.inline-state.err {
  color: var(--err);
  background: var(--err-soft);
}
.retry-btn {
  border: 1px solid currentColor;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 12px;
  padding: 2px 10px;
  border-radius: 999px;
  cursor: pointer;
}
.section {
  min-width: 0;
}
.section-title {
  margin: 0 0 10px;
  font-size: 12px;
  font-weight: 500;
  color: var(--muted);
}
.param-list {
  display: grid;
  grid-template-columns: minmax(88px, max-content) minmax(0, 1fr);
  gap: 8px 24px;
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
}
.param-list dt {
  color: var(--muted);
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 12.5px;
  word-break: break-word;
}
.param-list dd {
  margin: 0;
  color: var(--ink);
  white-space: pre-wrap;
  word-break: break-word;
}
.param-list--compact {
  gap: 6px 20px;
  font-size: 12.5px;
}
.param-list--compact dt {
  font-family: inherit;
  font-size: 12px;
}
.disclosure {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 0;
  background: transparent;
  padding: 2px 0;
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--muted);
  cursor: pointer;
}
.disclosure:hover {
  color: var(--ink);
}
.disclosure :deep(.ico) {
  transition: transform 140ms ease;
  color: var(--muted-2);
}
.disclosure :deep(.ico.open) {
  transform: rotate(180deg);
}
.count-hint {
  font-size: 12px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.thinking-body {
  margin-top: 10px;
}
.call-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.call-item {
  min-width: 0;
}
.call-name {
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 12.5px;
  color: var(--ink-2);
}
.call-code {
  margin-top: 8px;
}
.code {
  margin: 0;
  width: 100%;
  box-sizing: border-box;
  padding: 14px 16px;
  border-radius: var(--r, 10px);
  background: var(--md-code-block-bg, var(--surface-2));
  border: 1px solid var(--line);
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ink-2);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 28rem;
  overflow: auto;
}
.link-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0 -8px;
}
.subagent-row {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  padding: 7px 8px;
  border-radius: var(--r-sm, 7px);
  font: inherit;
  font-size: 13px;
  color: var(--ink);
  text-align: left;
  cursor: pointer;
}
.subagent-row:hover {
  background: var(--surface-2);
}
.subagent-name {
  font-weight: 500;
}
.subagent-meta {
  font-size: 12px;
  color: var(--muted);
}
.subagent-id {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted-2);
}
.image-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.image-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--ink-2);
}
.image-name {
  font-weight: 500;
  word-break: break-all;
}
.image-meta {
  font-size: 12px;
  color: var(--muted-2);
}
.meta-section {
  padding-top: 12px;
  border-top: 1px solid var(--line);
}
.meta-section.is-bare {
  padding-top: 0;
  border-top: 0;
}
.meta-section.is-bare .meta-body {
  margin-top: 0;
}
.meta-body {
  margin-top: 12px;
}
.meta-sub {
  margin-top: 16px;
}
.plain-link {
  border: 0;
  background: transparent;
  padding: 0;
  font-size: 12.5px;
  color: var(--ink-2);
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}
.plain-link:hover {
  color: var(--ink);
}
.hint,
.muted {
  margin: 0;
  font-size: 13px;
  color: var(--muted);
}
.mono {
  font-family: var(--mono), ui-monospace, monospace;
}
</style>
