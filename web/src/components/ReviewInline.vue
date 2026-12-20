<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import { t, tEnum } from "@/i18n";
import type { ReviewMessageView } from "@/composables/useReviewSession";
import { comfortScrollDelta } from "@/lib/comfortScroll";

const props = defineProps<{
  view: ReviewMessageView;
  projectId?: string | null;
  sessionId?: string | null;
  /** Earlier answers start as one row until the user opens them. */
  folded?: boolean;
}>();

const emit = defineEmits<{
  cancel: [];
  stage: [texts: string[]];
}>();

const cardEl = ref<HTMLElement | null>(null);
const pane = ref<"body" | "suggestions">("body");
const picked = ref<string[]>([]);
const scrollEl = ref<HTMLElement | null>(null);
const shade = ref<"none" | "top" | "bottom" | "both">("none");
const open = ref(false);
/** A finished review, including the latest, can be folded by hand. */
const collapsedByUser = ref(false);
const collapsed = computed(() => {
  if (props.view.querying) return false;
  if (collapsedByUser.value) return true;
  return Boolean(props.folded) && !open.value;
});

const bodyText = computed(() => props.view.body.trim());
const showConclusion = computed(
  () => !props.view.querying || bodyText.value.length > 140 || bodyText.value.includes("\n"),
);
// A finished review with no suggestions has nothing behind the second tab.
const showSwitch = computed(
  () =>
    props.view.suggestions.length > 0 ||
    (props.view.querying && bodyText.value.length > 0 && showConclusion.value),
);
const pending = computed(() => props.view.suggestions.filter((item) => !item.sent));
const pickedCount = computed(
  () => pending.value.filter((item) => picked.value.includes(item.id)).length,
);

function statusLabel(hint: string): string {
  return tEnum("chat.review.tools", hint, t("chat.review.running"));
}

function syncShade() {
  const el = scrollEl.value;
  if (!el || el.scrollHeight - el.clientHeight <= 2) {
    shade.value = "none";
    return;
  }
  const top = el.scrollTop > 2;
  const bottom = el.scrollTop + el.clientHeight < el.scrollHeight - 2;
  shade.value = top && bottom ? "both" : bottom ? "bottom" : top ? "top" : "none";
}

onMounted(() => {
  void nextTick(syncShade);
});

watch(
  () => [props.view.body, props.view.suggestions.length, props.view.querying, props.view.error, pane.value],
  () => {
    void nextTick(syncShade);
  },
);

watch(
  () => props.folded,
  (folded) => {
    if (folded) open.value = false;
  },
);

watch(
  () => props.view.querying,
  (querying) => {
    if (querying) collapsedByUser.value = false;
  },
);

function collapseCard() {
  open.value = false;
  collapsedByUser.value = true;
}

function expandCard() {
  open.value = true;
  collapsedByUser.value = false;
  // The card grows downward from the row that was already on screen.
  // Move the chat just enough that the opened card sits fully in the pane.
  void nextTick(() => {
    requestAnimationFrame(revealCard);
  });
}

function revealCard() {
  const card = cardEl.value;
  const scroller = card?.closest(".chat-scroll");
  if (!card || !(scroller instanceof HTMLElement)) return;
  const cardBox = card.getBoundingClientRect();
  const view = scroller.getBoundingClientRect();
  const delta = comfortScrollDelta({
    cardTop: cardBox.top,
    cardBottom: cardBox.bottom,
    viewTop: view.top,
    viewBottom: view.bottom,
  });
  if (Math.abs(delta) < 1) return;
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
  scroller.scrollTo({ top: scroller.scrollTop + delta, behavior: reduce ? "auto" : "smooth" });
}

watch(open, (value) => {
  if (value) void nextTick(syncShade);
});

watch(
  () => props.view.suggestions.length > 0 && !bodyText.value,
  (onlySuggestions) => {
    if (onlySuggestions) pane.value = "suggestions";
  },
  { immediate: true },
);

// Only defects that change a conclusion reach this list, so each new one starts
// selected. Seeding only new ids keeps a user's un-tick across re-renders.
const seeded = new Set<string>();
watch(
  () => props.view.suggestions.map((item) => item.id).join("|"),
  () => {
    const add: string[] = [];
    for (const item of props.view.suggestions) {
      if (seeded.has(item.id)) continue;
      seeded.add(item.id);
      if (!item.sent) add.push(item.id);
    }
    if (add.length) picked.value = [...picked.value, ...add];
  },
  { immediate: true },
);

// Evidence stays folded so the list reads as a short set of fixes.
const expanded = ref<string[]>([]);
function toggleBasis(id: string) {
  expanded.value = expanded.value.includes(id)
    ? expanded.value.filter((item) => item !== id)
    : [...expanded.value, id];
  void nextTick(syncShade);
}

function toggle(id: string) {
  picked.value = picked.value.includes(id)
    ? picked.value.filter((item) => item !== id)
    : [...picked.value, id];
}

function stageSuggestions() {
  const texts = pending.value
    .filter((item) => picked.value.includes(item.id))
    .map((item) => item.text.trim())
    .filter(Boolean);
  if (!texts.length) return;
  emit("stage", texts);
}
</script>

<template>
  <section
    v-if="view.querying || bodyText || view.suggestions.length || view.error"
    ref="cardEl"
    class="review-inline"
    :class="{ 'is-collapsed': collapsed }"
    data-testid="review-inline"
    :data-state="view.querying ? 'running' : 'idle'"
  >
    <button
      v-if="collapsed"
      type="button"
      class="review-fold"
      data-testid="review-fold"
      :aria-expanded="false"
      @click="expandCard"
    >
      <AtlasIcon name="i-review" size="sm" />
      <span class="review-inline-kicker">{{ t("chat.review.conclusion") }}</span>
      <AtlasIcon name="i-chevron" size="sm" class="review-fold-chev" />
    </button>

    <header v-else class="review-inline-status">
      <span class="review-inline-title">
        <AtlasIcon name="i-review" size="sm" />
        <span class="review-inline-kicker">{{ t("chat.review.action") }}</span>
      </span>
      <AtlasPillSwitch
        v-if="showSwitch"
        class="review-switch"
        :count="2"
        :index="pane === 'body' ? 0 : 1"
        :label="t('chat.review.switchLabel')"
      >
        <button
          type="button"
          role="tab"
          :class="{ active: pane === 'body' }"
          :aria-selected="pane === 'body'"
          @click="pane = 'body'"
        >
          {{ t("chat.review.bodyTab") }}
        </button>
        <button
          type="button"
          role="tab"
          :class="{ active: pane === 'suggestions' }"
          :aria-selected="pane === 'suggestions'"
          @click="pane = 'suggestions'"
        >
          {{ t("chat.review.suggestionsTab") }}
          <span v-if="pending.length" class="review-switch-count">{{ pending.length }}</span>
        </button>
      </AtlasPillSwitch>
      <button
        v-if="view.querying"
        type="button"
        class="review-inline-stop"
        :disabled="Boolean(view.cancelling)"
        @click="emit('cancel')"
      >
        {{ view.cancelling ? t("chat.review.stopping") : t("chat.review.stop") }}
      </button>
      <button
        v-else
        type="button"
        class="review-fold-toggle"
        data-testid="review-fold-toggle"
        :aria-expanded="true"
        :aria-label="t('chat.review.conclusion')"
        @click="collapseCard"
      >
        <AtlasIcon name="i-chevron" size="sm" class="review-fold-chev open" />
      </button>
    </header>

    <p v-if="!collapsed && view.querying" class="review-inline-live">
      <Transition name="review-swap" mode="out-in">
        <span :key="statusLabel(view.hint)" class="review-inline-shimmer">{{ statusLabel(view.hint) }}</span>
      </Transition>
    </p>

    <div
      v-if="!collapsed"
      ref="scrollEl"
      class="review-inline-scroll"
      :data-shade="shade"
      @scroll="syncShade"
    >
      <div v-if="pane === 'body' && view.querying && !showConclusion" class="review-inline-skeleton" aria-hidden="true">
        <span /><span /><span />
      </div>

      <p v-if="view.error" class="review-inline-error" role="alert">{{ view.error }}</p>

      <MarkdownMessage
        v-if="pane === 'body' && bodyText && showConclusion"
        class="review-inline-body"
        :content="view.body"
        :project-id="projectId"
        :session-id="sessionId"
      />

      <ul v-if="pane === 'suggestions'" class="review-suggest">
        <li
          v-for="item in view.suggestions"
          :key="item.id"
          class="review-row"
          :class="{ 'is-picked': !item.sent && picked.includes(item.id), 'is-sent': item.sent }"
        >
          <label v-if="!item.sent" class="review-item">
            <input
              type="checkbox"
              class="review-item-input"
              :checked="picked.includes(item.id)"
              @change="toggle(item.id)"
            />
            <span class="review-item-text">{{ item.text }}</span>
            <span class="review-item-check" aria-hidden="true">
              <svg viewBox="0 0 12 12"><path d="M2.6 6.3 5 8.6l4.4-5" /></svg>
            </span>
          </label>
          <div v-else class="review-item">
            <span class="review-item-text">{{ item.text }}</span>
            <span class="review-item-sent">{{ t("chat.review.sent") }}</span>
          </div>
          <template v-if="item.evidence">
            <button
              type="button"
              class="review-basis-toggle"
              :aria-expanded="expanded.includes(item.id)"
              @click="toggleBasis(item.id)"
            >
              {{ t("chat.review.evidenceToggle") }}
              <AtlasIcon name="i-chevron" size="sm" class="review-basis-chev" />
            </button>
            <div class="review-basis" :data-open="expanded.includes(item.id)">
              <div class="review-basis-inner">
                <p class="review-basis-text">{{ item.evidence }}</p>
              </div>
            </div>
          </template>
        </li>
      </ul>
    </div>

    <div v-if="!collapsed && pane === 'suggestions' && pending.length" class="review-inline-footer">
      <button type="button" class="review-send" :disabled="!pickedCount" @click="stageSuggestions">
        {{
          pickedCount
            ? t("chat.review.sendCount", { count: pickedCount })
            : t("chat.review.sendSuggestions")
        }}
      </button>
    </div>
  </section>
</template>

<style scoped>
/* Quiet surfaces: hairline borders at a few percent of ink, soft radii, no accents.
   Colour is reserved for the one thing the user acts on — what is selected. */
.review-inline {
  --rv-line: color-mix(in srgb, var(--ink) 8%, transparent);
  --rv-line-hover: color-mix(in srgb, var(--ink) 16%, transparent);
  --rv-fill: color-mix(in srgb, var(--ink) 4.5%, transparent);
  --rv-ease: cubic-bezier(0.32, 0.72, 0, 1);
  margin-top: 10px;
  align-self: stretch;
  display: flex;
  flex-direction: column;
  gap: 12px;
  box-sizing: border-box;
  width: 100%;
  max-width: 100%;
  padding: 12px 14px 14px;
  border: 1px solid var(--rv-line);
  border-radius: 16px;
  background: var(--bg);
  box-shadow: 0 1px 2px color-mix(in srgb, #000 3%, transparent);
}
.review-inline.is-collapsed {
  gap: 0;
  padding: 0;
}

/* Header */
.review-inline-status {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 28px;
  color: var(--ink);
}
.review-inline-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  margin-right: auto;
  color: var(--ink-2);
}
.review-inline-status :deep(.ico),
.review-fold :deep(.ico) {
  width: 16px;
  height: 16px;
}
.review-inline-kicker {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.005em;
  color: var(--ink);
}

/* Tabs use the shared AtlasPillSwitch; only the count inside a tab is local. */
.review-switch-count {
  margin-left: 4px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.review-inline-stop,
.review-fold-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  border: 0;
  border-radius: 999px;
  background: var(--rv-fill);
  color: var(--ink-2);
  font: inherit;
  cursor: pointer;
  transition: background 0.18s ease;
}
.review-inline-stop {
  padding: 0 12px;
  font-size: 12.5px;
  font-weight: 500;
}
.review-fold-toggle {
  width: 28px;
  padding: 0;
  color: var(--muted);
}
.review-inline-stop:hover,
.review-fold-toggle:hover {
  background: color-mix(in srgb, var(--ink) 8%, transparent);
}

/* Folded row */
.review-fold {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  height: 44px;
  padding: 0 14px;
  border: 0;
  border-radius: inherit;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.18s ease;
}
.review-fold:hover {
  background: color-mix(in srgb, var(--ink) 2.5%, transparent);
}
.review-fold .review-fold-chev {
  margin-left: auto;
}
.review-fold-chev {
  color: var(--muted);
  transition: transform 0.24s var(--rv-ease);
}
.review-fold-chev.open {
  transform: rotate(180deg);
}

/* Running */
.review-inline-live {
  margin: -4px 0 0;
  min-height: 20px;
}
.review-inline-shimmer {
  font-size: 13px;
  font-weight: 500;
  background: linear-gradient(
    90deg,
    var(--muted) 0%,
    var(--muted) 35%,
    var(--ink) 50%,
    var(--muted) 65%,
    var(--muted) 100%
  );
  background-size: 220% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: review-sweep 1.8s linear infinite;
}
.review-swap-enter-active,
.review-swap-leave-active {
  transition:
    opacity 0.28s var(--rv-ease),
    transform 0.28s var(--rv-ease),
    filter 0.28s var(--rv-ease);
}
.review-swap-enter-from {
  opacity: 0;
  transform: translateY(6px);
  filter: blur(2px);
}
.review-swap-leave-to {
  opacity: 0;
  transform: translateY(-6px);
  filter: blur(2px);
}
.review-inline-skeleton {
  position: relative;
  overflow: hidden;
  display: grid;
  gap: 10px;
  padding: 2px 0;
}
.review-inline-skeleton span {
  display: block;
  height: 10px;
  border-radius: 999px;
  background: var(--rv-fill);
}
.review-inline-skeleton span:nth-child(1) { width: 72%; }
.review-inline-skeleton span:nth-child(2) { width: 100%; }
.review-inline-skeleton span:nth-child(3) { width: 54%; }
.review-inline-skeleton::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    90deg,
    transparent 0%,
    color-mix(in srgb, var(--bg) 78%, #fff) 50%,
    transparent 100%
  );
  transform: translateX(-100%);
  animation: review-shine 1.6s ease-in-out infinite;
}

/* Scroll area */
/* The 6px side gutter lets row hover fills reach past the text edge without
   widening the scroll box (overflow is measured against the padding box). */
.review-inline-scroll {
  max-height: 440px;
  margin: 0 -6px;
  padding: 0 6px;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}
.review-inline-scroll[data-shade="bottom"] {
  mask-image: linear-gradient(#000 calc(100% - 40px), transparent);
}
.review-inline-scroll[data-shade="top"] {
  mask-image: linear-gradient(transparent, #000 40px);
}
.review-inline-scroll[data-shade="both"] {
  mask-image: linear-gradient(transparent, #000 40px, #000 calc(100% - 40px), transparent);
}
.review-inline-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--err-soft, color-mix(in srgb, #dc2626 8%, var(--bg)));
  color: var(--err, #dc2626);
  font-size: 13px;
  line-height: 1.5;
}
.review-inline :deep(.review-inline-body) {
  --md-fs: 14.5px;
  --md-lh: 24px;
}
.review-inline :deep(.review-inline-body p) {
  margin: 8px 0;
}
.review-inline :deep(.review-inline-body > :first-child) {
  margin-top: 0;
}
.review-inline :deep(.review-inline-body > :last-child) {
  margin-bottom: 0;
}

/* Suggestions: one flat list inside the card — rows split by hairlines, no boxes.
   The round check is the only selected-state signal. */
.review-suggest {
  list-style: none;
  margin: 0 -6px;
  padding: 0;
  display: flex;
  flex-direction: column;
}
.review-row {
  position: relative;
  padding: 12px;
  border-radius: 12px;
  transition: background 0.18s ease;
}
.review-row + .review-row::before {
  content: "";
  position: absolute;
  top: 0;
  left: 12px;
  right: 12px;
  height: 1px;
  background: var(--rv-line);
  transition: opacity 0.18s ease;
}
.review-row:not(.is-sent):hover {
  background: color-mix(in srgb, var(--ink) 3%, transparent);
}
.review-row:hover::before,
.review-row:hover + .review-row::before {
  opacity: 0;
}
.review-item {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  column-gap: 16px;
  align-items: start;
  margin: 0;
  cursor: pointer;
}
.review-row.is-sent .review-item {
  cursor: default;
}
.review-row:has(.review-item-input:focus-visible) {
  outline: 2px solid color-mix(in srgb, var(--blue) 35%, transparent);
  outline-offset: -2px;
}
.review-item-input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  opacity: 0;
  cursor: pointer;
}
.review-item-text {
  min-width: 0;
  font-size: 14px;
  line-height: 1.6;
  color: var(--ink);
  transition: color 0.18s ease;
}
.review-row:not(.is-picked) .review-item-text {
  color: var(--muted);
}
.review-item-check {
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  margin-top: 2px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--ink) 20%, transparent);
  transition:
    background 0.2s ease,
    box-shadow 0.2s ease;
}
.review-item-check svg {
  width: 12px;
  height: 12px;
}
.review-item-check path {
  fill: none;
  stroke: #fff;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-dasharray: 14;
  stroke-dashoffset: 14;
  transition: stroke-dashoffset 0.24s var(--rv-ease) 0.04s;
}
.review-row.is-picked .review-item-check {
  background: var(--blue);
  box-shadow: inset 0 0 0 1.5px var(--blue);
}
.review-row.is-picked .review-item-check path {
  stroke-dashoffset: 0;
}
.review-item-sent {
  margin-top: 2px;
  color: var(--muted);
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
}

/* Evidence: folded under a quiet text toggle, opens with a height ease */
.review-basis-toggle {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin: 4px 0 0 -6px;
  padding: 2px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background 0.18s ease;
}
.review-basis-toggle:hover {
  color: var(--ink);
  background: color-mix(in srgb, var(--ink) 5%, transparent);
}
.review-basis-toggle :deep(.ico) {
  width: 14px;
  height: 14px;
}
.review-basis-chev {
  transition: transform 0.24s var(--rv-ease);
}
.review-basis-toggle[aria-expanded="true"] .review-basis-chev {
  transform: rotate(180deg);
}
.review-basis {
  display: grid;
  grid-template-rows: 0fr;
  opacity: 0;
  transition:
    grid-template-rows 0.32s var(--rv-ease),
    opacity 0.24s ease;
}
.review-basis[data-open="true"] {
  grid-template-rows: 1fr;
  opacity: 1;
}
.review-basis-inner {
  min-height: 0;
  overflow: hidden;
}
.review-basis-text {
  margin: 6px 0 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--rv-fill);
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.6;
}

/* Footer */
.review-inline-footer {
  display: flex;
  justify-content: flex-end;
}
.review-send {
  height: 32px;
  padding: 0 16px;
  border: 0;
  border-radius: 999px;
  background: var(--ink);
  color: var(--bg);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  transition:
    opacity 0.18s ease,
    transform 0.12s ease;
}
.review-send:hover:not(:disabled) {
  opacity: 0.86;
}
.review-send:active:not(:disabled) {
  transform: scale(0.97);
}
.review-send:disabled {
  background: var(--rv-fill);
  color: var(--muted);
  cursor: not-allowed;
}

@keyframes review-sweep {
  0% { background-position: 100% 0; }
  100% { background-position: -100% 0; }
}
@keyframes review-shine {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(100%); }
}
@media (prefers-reduced-motion: reduce) {
  .review-inline-shimmer,
  .review-inline-skeleton::after {
    animation: none;
  }
  .review-inline-shimmer {
    color: var(--muted);
    background: none;
  }
  .review-swap-enter-active,
  .review-swap-leave-active,
  .review-row,
  .review-item-text,
  .review-item-check,
  .review-item-check path,
  .review-basis,
  .review-basis-chev,
  .review-send,
  .review-fold-chev {
    transition: none;
  }
}
</style>
