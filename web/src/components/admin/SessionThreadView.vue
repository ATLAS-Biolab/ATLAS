<template>
  <div class="thread-layout" :class="{ 'has-toc': showToc }">
    <nav v-if="showToc" class="turn-toc" :aria-label="t('admin.drawer.messageStream')">
      <div v-if="hasMore || loadMoreError" class="load-earlier">
        <p v-if="loadMoreError" class="load-earlier-err">{{ loadMoreError }}</p>
        <button
          v-if="hasMore"
          type="button"
          class="load-earlier-btn"
          :disabled="loadingMore"
          @click="emit('load-earlier')"
        >
          {{
            loadingMore
              ? t("common.loading")
              : loadMoreError
                ? t("common.retry")
                : t("admin.drawer.loadEarlier")
          }}
        </button>
      </div>
      <button
        v-for="turn in turns"
        :key="turn.key"
        type="button"
        class="toc-item"
        :class="{ active: activeTurnKey === turn.key }"
        :title="turn.tocTitle"
        @click="jumpToTurn(turn.key)"
      >
        <span v-if="!hasMore && turn.turnNumber > 0" class="toc-num">{{ turn.turnNumber }}</span>
        <span class="toc-text">{{ turn.tocLabel }}</span>
        <span
          v-if="showRunDot(turn.run)"
          class="state-dot"
          :data-tone="activityTone(turn.run?.state)"
        />
        <span v-else-if="turn.durationText" class="toc-dur">{{ turn.durationText }}</span>
      </button>
    </nav>

    <div ref="scrollEl" class="thread-scroll" @scroll.passive="onThreadScroll">
      <div class="thread-column">
        <div v-if="!showToc && (hasMore || loadMoreError)" class="load-earlier">
          <p v-if="loadMoreError" class="load-earlier-err">{{ loadMoreError }}</p>
          <button
            v-if="hasMore"
            type="button"
            class="load-earlier-btn"
            :disabled="loadingMore"
            @click="emit('load-earlier')"
          >
            {{
              loadingMore
                ? t("common.loading")
                : loadMoreError
                  ? t("common.retry")
                  : t("admin.drawer.loadEarlier")
            }}
          </button>
        </div>

        <section v-if="unlinkedSubagents.length" class="unlinked-box">
          <button type="button" class="disclosure" @click="showUnlinked = !showUnlinked">
            <AtlasIcon name="i-chevron" size="xs" :class="{ open: showUnlinked }" />
            <span>{{ t("admin.drawer.subagentRunsTitle", { n: unlinkedSubagents.length }) }}</span>
          </button>
          <div v-if="showUnlinked" class="subagent-list">
            <button
              v-for="run in unlinkedSubagents"
              :key="run.run_id"
              type="button"
              class="subagent-chip"
              @click="emit('open-session', run.session_id || `web_sub_${run.run_id}`)"
            >
              <span class="state-dot" :data-tone="activityTone(run.state)" />
              <span class="subagent-name">{{ run.agent_id || run.run_id }}</span>
              <span class="subagent-meta">{{ formatRunMeta(run) }}</span>
              <AtlasIcon name="i-arrow-ur" size="xs" class="subagent-arrow" />
            </button>
          </div>
        </section>

        <div v-if="!turns.length" class="empty-note">{{ t("admin.drawer.noMessages") }}</div>

        <div v-for="(turn, idx) in turns" :key="`${sessionId}:${turn.key}`" class="turn-slot" :class="{ divided: idx > 0 }">
          <SessionTurnItem
            :turn="turn"
            :subagent-runs="subagentRuns"
            :details-by-id="detailsById"
            :has-more="hasMore"
            :parent-session-id="parentSessionId"
            @open-session="(id) => emit('open-session', id)"
            @nav-back="emit('nav-back')"
            @load-detail="(msg, force) => emit('load-detail', msg, force)"
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type {
  AdminMessageDetailState,
  AdminMessageRow,
  AdminRunRow,
} from "@/composables/useAdminMonitoring";
import { t } from "@/i18n";
import { activityTone, buildSessionThread, formatRunMeta } from "./sessionHistory";
import SessionTurnItem from "./SessionTurnItem.vue";

const props = withDefaults(
  defineProps<{
    messages: AdminMessageRow[];
    runs?: AdminRunRow[];
    subagentRuns?: AdminRunRow[];
    detailsById?: Record<string, AdminMessageDetailState>;
    hasMore: boolean;
    loadingMore: boolean;
    loadMoreError?: string;
    sessionId?: string;
    parentSessionId?: string | null;
  }>(),
  {
    runs: () => [],
    subagentRuns: () => [],
    detailsById: () => ({}),
    loadMoreError: "",
    sessionId: "",
    parentSessionId: null,
  },
);

const emit = defineEmits<{
  "open-session": [sessionId: string];
  "nav-back": [];
  "load-earlier": [];
  "load-detail": [msg: AdminMessageRow, force?: boolean];
}>();

const scrollEl = ref<HTMLElement | null>(null);
const activeTurnKey = ref("");
const showUnlinked = ref(false);
let lastFirstMsgId = "";
let lastMsgCount = 0;
let scrollRaf = 0;

const thread = computed(() =>
  buildSessionThread({
    messages: props.messages,
    runs: props.runs,
    subagentRuns: props.subagentRuns,
  }),
);
const turns = computed(() => thread.value.turns);
const unlinkedSubagents = computed(() => thread.value.unlinkedSubagents);
const showToc = computed(() => turns.value.length >= 2);

function showRunDot(run: AdminRunRow | null): boolean {
  if (!run) return false;
  const tone = activityTone(run.state);
  return tone === "err" || tone === "run" || tone === "warn";
}

function findTurnNode(key: string): HTMLElement | null {
  const el = scrollEl.value;
  if (!el) return null;
  return el.querySelector<HTMLElement>(`[data-turn-key="${key.replace(/"/g, '\\"')}"]`);
}

function scrollToLatestTurn() {
  void nextTick(() => {
    const el = scrollEl.value;
    const latest = turns.value[turns.value.length - 1];
    if (!el || !latest) return;
    activeTurnKey.value = latest.key;
    if (turns.value.length <= 1) {
      el.scrollTop = 0;
      return;
    }
    findTurnNode(latest.key)?.scrollIntoView({ block: "start" });
  });
}

function jumpToTurn(key: string) {
  activeTurnKey.value = key;
  findTurnNode(key)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function syncActiveTurn() {
  scrollRaf = 0;
  const el = scrollEl.value;
  if (!el || !showToc.value) return;
  const top = el.getBoundingClientRect().top + 48;
  let current = turns.value[0]?.key ?? "";
  for (const node of el.querySelectorAll<HTMLElement>("[data-turn-key]")) {
    if (node.getBoundingClientRect().top <= top) {
      current = node.dataset.turnKey || current;
    } else {
      break;
    }
  }
  activeTurnKey.value = current;
}

function onThreadScroll() {
  if (!showToc.value || scrollRaf) return;
  scrollRaf = requestAnimationFrame(syncActiveTurn);
}

watch(
  () => props.sessionId,
  () => {
    showUnlinked.value = false;
    activeTurnKey.value = "";
    lastFirstMsgId = "";
    lastMsgCount = 0;
  },
);

watch(
  () => props.messages,
  (list) => {
    const firstId = list[0]?.id ?? "";
    const el = scrollEl.value;
    const isPrepend =
      Boolean(el) &&
      lastMsgCount > 0 &&
      list.length > lastMsgCount &&
      Boolean(lastFirstMsgId) &&
      firstId !== lastFirstMsgId &&
      list.some((m) => m.id === lastFirstMsgId);
    const prevHeight = el?.scrollHeight ?? 0;
    const prevTop = el?.scrollTop ?? 0;
    const wasEmpty = lastMsgCount === 0 && list.length > 0;
    lastFirstMsgId = firstId;
    lastMsgCount = list.length;
    if (isPrepend && el) {
      void nextTick(() => {
        el.scrollTop = prevTop + (el.scrollHeight - prevHeight);
      });
    } else if (wasEmpty) {
      scrollToLatestTurn();
    }
  },
  { flush: "pre" },
);

onMounted(() => {
  lastFirstMsgId = props.messages[0]?.id ?? "";
  lastMsgCount = props.messages.length;
  scrollToLatestTurn();
});

onUnmounted(() => {
  if (scrollRaf) cancelAnimationFrame(scrollRaf);
});
</script>

<style scoped>
@import "./monitoringBadges.css";

.thread-layout {
  flex: 1;
  min-height: 0;
  display: flex;
  background: var(--bg);
}
.thread-layout.has-toc {
  display: grid;
  grid-template-columns: 228px minmax(0, 1fr);
}
.turn-toc {
  min-height: 0;
  overflow: auto;
  padding: 10px 8px 20px;
  background: var(--surface, var(--bg));
  border-right: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.toc-item {
  width: 100%;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 7px;
  border: 0;
  background: transparent;
  padding: 7px 10px;
  border-radius: 7px;
  font: inherit;
  font-size: 12.5px;
  color: var(--ink-2);
  text-align: left;
  cursor: pointer;
  transition: background-color 110ms ease, color 110ms ease;
}
.toc-item:hover { background: var(--overlay-hover, var(--surface-2)); color: var(--ink); }
.toc-item.active { background: var(--surface-2); color: var(--ink); font-weight: 550; }
.toc-num {
  flex: none;
  min-width: 16px;
  font-size: 11.5px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.toc-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.toc-dur {
  flex: none;
  font-size: 11px;
  color: var(--muted-2);
  font-variant-numeric: tabular-nums;
}
.thread-scroll {
  flex: 1;
  min-height: 0;
  min-width: 0;
  overflow-y: auto;
  overflow-x: hidden;
}
.thread-column {
  max-width: 780px;
  margin: 0 auto;
  padding: 20px 28px 56px;
  display: flex;
  flex-direction: column;
  gap: 26px;
}
.turn-slot.divided {
  padding-top: 24px;
  border-top: 1px solid var(--line);
}
.load-earlier {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 6px;
}
.load-earlier-err {
  margin: 0;
  font-size: 12px;
  color: var(--err);
  text-align: center;
}
.load-earlier-btn {
  width: 100%;
  height: 30px;
  border: 1px solid var(--line);
  background: var(--bg);
  color: var(--ink-2);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  border-radius: 999px;
  cursor: pointer;
}
.load-earlier-btn:hover:not(:disabled) { background: var(--surface-2); color: var(--ink); }
.load-earlier-btn:disabled { opacity: 0.5; cursor: default; }
.unlinked-box {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line);
}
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
.disclosure:hover { color: var(--ink); }
.disclosure :deep(.ico) { color: var(--muted-2); transition: transform 140ms ease; }
.disclosure :deep(.ico.open) { transform: rotate(180deg); }
.subagent-list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  margin-top: 4px;
}
.subagent-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 0;
  background: transparent;
  padding: 4px 8px;
  margin-left: -8px;
  border-radius: 7px;
  font: inherit;
  font-size: 12px;
  color: var(--ink-2);
  cursor: pointer;
  white-space: nowrap;
}
.subagent-chip:hover { background: var(--surface-2); color: var(--ink); }
.subagent-name { font-weight: 500; }
.subagent-meta { font-size: 11.5px; color: var(--muted-2); font-variant-numeric: tabular-nums; }
.subagent-arrow { color: var(--muted-2); opacity: 0; transition: opacity 110ms ease; }
.subagent-chip:hover .subagent-arrow { opacity: 0.85; }
.empty-note {
  padding: 48px 0;
  text-align: center;
  font-size: 13.5px;
  color: var(--muted);
}
@media (max-width: 860px) {
  .thread-layout.has-toc { display: flex; }
  .turn-toc { display: none; }
  .thread-column { padding: 16px 16px 40px; }
}
</style>
