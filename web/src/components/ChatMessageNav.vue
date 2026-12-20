<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { formatClockHHMM, formatMessageRangeTime } from "@/lib/formatTime";
import {
  buildNavRailEntries,
  formatNavGroupRowText,
  NAV_GROUP_SIZE,
  type ChatMessageNavItem,
  type NavRailGroupEntry,
  type NavRailSingleEntry,
} from "@/lib/messageNavGroups";

export type { ChatMessageNavItem };

const props = withDefaults(
  defineProps<{
    items: ChatMessageNavItem[];
    activeId: string | null;
    variant?: "dropdown" | "rail";
    /** 每满多少条消息收拢为一颗圆点分组。 */
    groupSize?: number;
  }>(),
  {
    variant: "dropdown",
    groupSize: NAV_GROUP_SIZE,
  },
);

const emit = defineEmits<{
  navigate: [id: string];
}>();

const open = ref(false);
const hoveredRailId = ref<string | null>(null);
const hoveredRailPeekTop = ref<string>("50%");
const openGroupId = ref<string | null>(null);
const pinnedGroupId = ref<string | null>(null);
const groupListShade = ref<"none" | "top" | "bottom" | "both">("none");

const railRootRef = ref<HTMLElement | null>(null);
const railBodyRef = ref<HTMLElement | null>(null);
const groupListRef = ref<HTMLElement | null>(null);
const listRef = ref<HTMLElement | null>(null);

let closeTimer: number | null = null;
let railCloseTimer: number | null = null;

const isRail = computed(() => props.variant === "rail");
const showRail = computed(() => isRail.value && props.items.length >= 4);
const railEntries = computed(() =>
  buildNavRailEntries(props.items, props.activeId, props.groupSize),
);

const hoveredRailItem = computed(() => {
  if (!hoveredRailId.value) return null;
  const entry = railEntries.value.find(
    (item): item is NavRailSingleEntry =>
      item.kind === "single" && item.id === hoveredRailId.value,
  );
  return entry?.item ?? null;
});

const activeRailGroup = computed(() => {
  if (!openGroupId.value) return null;
  return (
    railEntries.value.find(
      (entry): entry is NavRailGroupEntry =>
        entry.kind === "group" && entry.id === openGroupId.value,
    ) ?? null
  );
});

const railPeekStyle = computed(() => ({ top: hoveredRailPeekTop.value }));

function isFirstSingleAfterGroups(index: number): boolean {
  return (
    index > 0 &&
    railEntries.value[index]?.kind === "single" &&
    railEntries.value[index - 1]?.kind === "group"
  );
}

function groupMetaLabel(group: NavRailGroupEntry): string {
  const firstTs = group.items.find((item) => item.createdAt)?.createdAt;
  let lastTs: string | undefined;
  for (let i = group.items.length - 1; i >= 0; i -= 1) {
    if (group.items[i].createdAt) {
      lastTs = group.items[i].createdAt;
      break;
    }
  }
  const range = formatMessageRangeTime(firstTs, lastTs);
  const countLabel = t("chat.nav.groupCount", { count: group.items.length });
  return range ? `${range} · ${countLabel}` : countLabel;
}

function rowTimeLabel(item: ChatMessageNavItem): string {
  return formatClockHHMM(item.createdAt) || `#${item.index}`;
}

function clearCloseTimer() {
  if (closeTimer !== null) {
    window.clearTimeout(closeTimer);
    closeTimer = null;
  }
}

function clearRailCloseTimer() {
  if (railCloseTimer !== null) {
    window.clearTimeout(railCloseTimer);
    railCloseTimer = null;
  }
}

function closeRailOverlays() {
  clearRailCloseTimer();
  hoveredRailId.value = null;
  openGroupId.value = null;
  pinnedGroupId.value = null;
}

function syncGroupListShade() {
  const el = groupListRef.value;
  if (!el) {
    groupListShade.value = "none";
    return;
  }
  const top = el.scrollTop > 4;
  const bottom = el.scrollTop + el.clientHeight < el.scrollHeight - 4;
  groupListShade.value = top && bottom ? "both" : top ? "top" : bottom ? "bottom" : "none";
}

function scrollGroupActiveIntoView() {
  nextTick(() => {
    const list = groupListRef.value;
    if (!list) return;
    const active = props.activeId
      ? (list.querySelector(`[data-group-nav-id="${props.activeId}"]`) as HTMLElement | null)
      : null;
    if (active) {
      const targetTop = active.offsetTop - list.clientHeight * 0.35 + active.offsetHeight / 2;
      const maxScroll = Math.max(0, list.scrollHeight - list.clientHeight);
      list.scrollTop = Math.max(0, Math.min(targetTop, maxScroll));
    } else {
      list.scrollTop = 0;
    }
    syncGroupListShade();
  });
}

function onSingleEnter(entry: NavRailSingleEntry, entryIndex: number, event: MouseEvent) {
  clearRailCloseTimer();
  openGroupId.value = null;
  pinnedGroupId.value = null;
  hoveredRailId.value = entry.id;

  const rowEl = event.currentTarget as HTMLElement | null;
  const bodyEl = railBodyRef.value;
  if (rowEl && bodyEl && bodyEl.clientHeight > 0 && rowEl.offsetHeight > 0) {
    const topPx = rowEl.offsetTop + rowEl.offsetHeight / 2 - bodyEl.scrollTop;
    hoveredRailPeekTop.value = `${Math.max(0, Math.min(bodyEl.clientHeight, topPx))}px`;
  } else {
    const ratio = (entryIndex + 0.5) / Math.max(railEntries.value.length, 1);
    hoveredRailPeekTop.value = `${ratio * 100}%`;
  }
}

function onGroupEnter(group: NavRailGroupEntry) {
  clearRailCloseTimer();
  hoveredRailId.value = null;
  if (pinnedGroupId.value && pinnedGroupId.value !== group.id) {
    pinnedGroupId.value = null;
  }
  const changed = openGroupId.value !== group.id;
  openGroupId.value = group.id;
  if (changed) scrollGroupActiveIntoView();
}

function onGroupClick(group: NavRailGroupEntry) {
  clearRailCloseTimer();
  hoveredRailId.value = null;
  if (pinnedGroupId.value === group.id) {
    pinnedGroupId.value = null;
    openGroupId.value = null;
    return;
  }
  pinnedGroupId.value = group.id;
  openGroupId.value = group.id;
  scrollGroupActiveIntoView();
}

function onGroupPopoverEnter() {
  clearRailCloseTimer();
}

function onRailLeave() {
  hoveredRailId.value = null;
  if (pinnedGroupId.value) return;
  clearRailCloseTimer();
  railCloseTimer = window.setTimeout(() => {
    openGroupId.value = null;
    railCloseTimer = null;
  }, 160);
}

function showPanel() {
  if (!props.items.length || isRail.value) return;
  clearCloseTimer();
  open.value = true;
  scrollActiveIntoView();
}

function scrollActiveIntoView() {
  nextTick(() => {
    const list = listRef.value;
    if (!list) return;
    const targetId = props.activeId ?? props.items[props.items.length - 1]?.id;
    if (!targetId) return;
    const active = list.querySelector(`[data-nav-id="${targetId}"]`) as HTMLElement | null;
    if (!active) return;
    const itemTop = active.offsetTop;
    const itemHeight = active.offsetHeight;
    const listHeight = list.clientHeight;
    const maxScroll = Math.max(0, list.scrollHeight - listHeight);
    const bottomInset = 56;
    const topInset = listHeight * 0.35;

    let scrollTop = itemTop - topInset + itemHeight / 2;
    const maxComfortScroll = itemTop + itemHeight + bottomInset - listHeight;
    scrollTop = Math.min(scrollTop, maxComfortScroll);
    list.scrollTop = Math.max(0, Math.min(scrollTop, maxScroll));
  });
}

function scheduleClose() {
  if (isRail.value) return;
  clearCloseTimer();
  closeTimer = window.setTimeout(() => {
    open.value = false;
    closeTimer = null;
  }, 160);
}

function togglePanel() {
  if (!props.items.length || isRail.value) return;
  open.value = !open.value;
  if (open.value) scrollActiveIntoView();
}

function handleNavigate(id: string) {
  emit("navigate", id);
  open.value = false;
  closeRailOverlays();
}

function onDocumentPointerDown(event: PointerEvent) {
  const target = event.target as Node | null;
  if (open.value && !isRail.value) {
    const root = document.getElementById("chat-message-nav-root");
    if (!target || !root?.contains(target)) {
      open.value = false;
    }
  }
  if ((openGroupId.value || pinnedGroupId.value) && isRail.value) {
    if (!target || !railRootRef.value?.contains(target)) {
      closeRailOverlays();
    }
  }
}

function onDocumentKeyDown(event: KeyboardEvent) {
  if (event.key !== "Escape") return;
  if (open.value) open.value = false;
  if (openGroupId.value || pinnedGroupId.value || hoveredRailId.value) {
    closeRailOverlays();
  }
}

onMounted(() => {
  document.addEventListener("pointerdown", onDocumentPointerDown);
  document.addEventListener("keydown", onDocumentKeyDown);
});

watch(
  () => props.activeId,
  () => {
    if (open.value) scrollActiveIntoView();
    if (activeRailGroup.value) scrollGroupActiveIntoView();
  },
);

watch(
  () => props.items.length,
  () => {
    if (openGroupId.value && !activeRailGroup.value) {
      closeRailOverlays();
    }
  },
);

onUnmounted(() => {
  document.removeEventListener("pointerdown", onDocumentPointerDown);
  document.removeEventListener("keydown", onDocumentKeyDown);
  clearCloseTimer();
  clearRailCloseTimer();
});
</script>

<template>
  <!-- 右侧目录轨：每满 20 条折叠为一颗圆点（悬停展开 20 条列表），剩余不足 20 条保持短横线 -->
  <div
    v-if="showRail"
    ref="railRootRef"
    class="chat-message-nav chat-message-nav--rail"
    @mouseleave="onRailLeave"
  >
    <div
      ref="railBodyRef"
      class="chat-message-nav__rail-body"
      :aria-label="t('chat.nav.outline')"
    >
      <template v-for="(entry, entryIndex) in railEntries" :key="entry.id">
        <button
          v-if="entry.kind === 'group'"
          type="button"
          class="chat-message-nav__rail-row chat-message-nav__rail-row--group"
          :class="{
            'is-active': entry.active,
            'is-open': entry.id === openGroupId,
          }"
          :aria-expanded="entry.id === openGroupId"
          :aria-label="
            t('chat.nav.groupAria', {
              start: entry.startIndex,
              end: entry.endIndex,
              count: entry.items.length,
            })
          "
          @mouseenter="onGroupEnter(entry)"
          @focus="onGroupEnter(entry)"
          @click.stop="onGroupClick(entry)"
        >
          <span class="chat-message-nav__rail-dot" />
        </button>

        <button
          v-else
          type="button"
          class="chat-message-nav__rail-row chat-message-nav__rail-row--dash"
          :class="{
            'is-active': entry.active,
            'is-hover': entry.id === hoveredRailId,
            'is-after-group': isFirstSingleAfterGroups(entryIndex),
          }"
          :aria-label="
            t('chat.nav.jumpToMessage', {
              index: entry.item.index,
              preview: entry.item.preview,
            })
          "
          @mouseenter="onSingleEnter(entry, entryIndex, $event)"
          @click="handleNavigate(entry.item.id)"
        >
          <span class="chat-message-nav__rail-dash" />
        </button>
      </template>
    </div>

    <!-- 单条短横线悬停预览 -->
    <div
      v-if="hoveredRailItem"
      class="chat-message-nav__rail-peek"
      :style="railPeekStyle"
    >
      {{ hoveredRailItem.detail || hoveredRailItem.preview }}
    </div>

    <!-- 20 条折叠分组悬停卡片 -->
    <Transition name="chat-message-nav-group">
      <div
        v-if="activeRailGroup"
        class="chat-message-nav__group-popover"
        role="menu"
        :aria-label="
          t('chat.nav.groupTitle', {
            start: activeRailGroup.startIndex,
            end: activeRailGroup.endIndex,
          })
        "
        @mouseenter="onGroupPopoverEnter"
        @mouseleave="onRailLeave"
      >
        <div class="chat-message-nav__group-head">
          <div class="chat-message-nav__group-title">
            {{
              t("chat.nav.groupTitle", {
                start: activeRailGroup.startIndex,
                end: activeRailGroup.endIndex,
              })
            }}
          </div>
          <div class="chat-message-nav__group-meta">
            {{ groupMetaLabel(activeRailGroup) }}
          </div>
        </div>
        <div
          ref="groupListRef"
          class="chat-message-nav__group-list"
          :data-shade="groupListShade"
          @scroll="syncGroupListShade"
        >
          <button
            v-for="item in activeRailGroup.items"
            :key="item.id"
            type="button"
            class="chat-message-nav__group-item"
            :class="{ 'is-active': item.id === activeId }"
            :data-group-nav-id="item.id"
            role="menuitem"
            :aria-label="t('chat.nav.jumpTo', { index: item.index, preview: item.preview })"
            :title="formatNavGroupRowText(item)"
            @click="handleNavigate(item.id)"
          >
            <span class="chat-message-nav__group-time">{{ rowTimeLabel(item) }}</span>
            <span class="chat-message-nav__group-text">{{ formatNavGroupRowText(item) }}</span>
          </button>
        </div>
      </div>
    </Transition>
  </div>

  <!-- 标题栏下拉：项目/面板布局 -->
  <div
    v-else-if="items.length > 0"
    id="chat-message-nav-root"
    class="chat-message-nav chat-message-nav--dropdown"
    @mouseenter="showPanel"
    @mouseleave="scheduleClose"
  >
    <button
      type="button"
      class="chat-message-nav__trigger"
      :class="{ 'is-open': open }"
      :aria-label="t('chat.nav.history')"
      :title="t('chat.nav.history')"
      @click.stop="togglePanel"
    >
      <AtlasIcon name="i-history" size="sm" />
    </button>

    <Transition name="chat-message-nav-panel" @after-enter="scrollActiveIntoView">
      <div
        v-if="open"
        class="chat-message-nav__panel"
        role="menu"
        :aria-label="t('chat.nav.history')"
        @mouseenter="showPanel"
        @mouseleave="scheduleClose"
      >
        <div class="chat-message-nav__head">{{ t("chat.nav.history") }}</div>
        <div ref="listRef" class="chat-message-nav__list">
          <button
            v-for="item in items"
            :key="item.id"
            type="button"
            class="chat-message-nav__item"
            :class="{ 'is-active': item.id === activeId }"
            :data-nav-id="item.id"
            role="menuitem"
            :aria-label="t('chat.nav.jumpTo', { index: item.index, preview: item.preview })"
            :title="item.preview"
            @click="handleNavigate(item.id)"
          >
            <span class="chat-message-nav__index">{{ item.index }}</span>
            <span class="chat-message-nav__preview">{{ item.preview }}</span>
          </button>
        </div>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.chat-message-nav--rail {
  position: absolute;
  right: 10px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 20;
  pointer-events: auto;
}

.chat-message-nav__rail-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 18px;
  max-height: min(300px, 46vh);
  overflow-y: auto;
  overflow-x: visible;
  scrollbar-width: none;
}
.chat-message-nav__rail-body::-webkit-scrollbar {
  display: none;
}

.chat-message-nav__rail-row {
  position: relative;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
}

.chat-message-nav__rail-row--dash {
  height: 10px;
}

.chat-message-nav__rail-row--dash.is-after-group {
  margin-top: 4px;
}

.chat-message-nav__rail-row--group {
  height: 14px;
  transition: height 0.16s ease;
}

.chat-message-nav__rail-row--group.is-open {
  height: 18px;
}

.chat-message-nav__rail-dot {
  display: block;
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: var(--line-strong);
  opacity: 0.72;
  transition:
    width 0.16s ease,
    height 0.16s ease,
    background-color 0.16s ease,
    opacity 0.16s ease;
}

.chat-message-nav__rail-row--group.is-active .chat-message-nav__rail-dot {
  background: var(--ink);
  opacity: 1;
}

.chat-message-nav__rail-row--group.is-open .chat-message-nav__rail-dot,
.chat-message-nav__rail-row--group:hover .chat-message-nav__rail-dot {
  width: 6px;
  height: 14px;
  background: var(--ink);
  opacity: 1;
}

.chat-message-nav__rail-dash {
  display: block;
  width: 10px;
  height: 1.5px;
  border-radius: 999px;
  background: var(--line-strong);
  transition:
    width 0.12s ease,
    height 0.12s ease,
    background-color 0.12s ease;
}

.chat-message-nav__rail-row--dash.is-active .chat-message-nav__rail-dash,
.chat-message-nav__rail-row--dash.is-hover .chat-message-nav__rail-dash {
  width: 14px;
  height: 2px;
  background: var(--ink);
}

.chat-message-nav__rail-peek {
  position: absolute;
  right: 22px;
  z-index: 30;
  width: 248px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg);
  box-shadow: var(--shadow-lg);
  color: var(--ink);
  font-size: 12.5px;
  font-weight: 450;
  line-height: 1.55;
  letter-spacing: 0.01em;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  text-align: left;
  pointer-events: none;
  transform: translateY(-50%);
}

/* 20 条折叠分组卡片：带右侧隐形悬停桥，鼠标从圆点滑入卡片不会闪退 */
.chat-message-nav__group-popover {
  position: absolute;
  right: 24px;
  top: 50%;
  transform: translateY(-50%);
  z-index: 35;
  width: min(312px, calc(100vw - 56px));
  max-height: min(368px, 64vh);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--bg);
  box-shadow:
    0 4px 16px rgba(15, 23, 42, 0.08),
    0 14px 36px rgba(15, 23, 42, 0.12);
  overflow: visible;
  pointer-events: auto;
}

.chat-message-nav__group-popover::after {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  right: -12px;
  width: 12px;
}

.chat-message-nav__group-head {
  flex: none;
  padding: 14px 16px 10px;
}

.chat-message-nav__group-title {
  font-size: 14px;
  font-weight: 650;
  line-height: 1.35;
  color: var(--ink);
}

.chat-message-nav__group-meta {
  margin-top: 3px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--muted);
}

.chat-message-nav__group-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 8px 10px;
  border-radius: 0 0 15px 15px;
  display: flex;
  flex-direction: column;
  gap: 1px;
  scrollbar-width: thin;
  scrollbar-color: var(--line-strong) transparent;
}

.chat-message-nav__group-list::-webkit-scrollbar {
  width: 5px;
}

.chat-message-nav__group-list::-webkit-scrollbar-thumb {
  background: var(--line-strong);
  border-radius: 999px;
}

.chat-message-nav__group-list::-webkit-scrollbar-track {
  background: transparent;
}

.chat-message-nav__group-list[data-shade="bottom"] {
  -webkit-mask-image: linear-gradient(#000 calc(100% - 26px), transparent);
  mask-image: linear-gradient(#000 calc(100% - 26px), transparent);
}

.chat-message-nav__group-list[data-shade="top"] {
  -webkit-mask-image: linear-gradient(transparent, #000 18px);
  mask-image: linear-gradient(transparent, #000 18px);
}

.chat-message-nav__group-list[data-shade="both"] {
  -webkit-mask-image: linear-gradient(
    transparent,
    #000 18px,
    #000 calc(100% - 26px),
    transparent
  );
  mask-image: linear-gradient(
    transparent,
    #000 18px,
    #000 calc(100% - 26px),
    transparent
  );
}

.chat-message-nav__group-item {
  display: flex;
  align-items: baseline;
  gap: 10px;
  width: 100%;
  padding: 6px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.chat-message-nav__group-item:hover {
  background: var(--surface-2);
}

.chat-message-nav__group-item.is-active {
  background: var(--surface-2);
}

.chat-message-nav__group-time {
  flex: none;
  min-width: 34px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.45;
  color: var(--muted);
}

.chat-message-nav__group-item.is-active .chat-message-nav__group-time {
  color: var(--ink-2);
  font-weight: 550;
}

.chat-message-nav__group-text {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  line-height: 1.45;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-message-nav__group-item.is-active .chat-message-nav__group-text {
  font-weight: 550;
}

.chat-message-nav-group-enter-active,
.chat-message-nav-group-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}

.chat-message-nav-group-enter-from,
.chat-message-nav-group-leave-to {
  opacity: 0;
  transform: translateY(-50%) translateX(4px);
}

.chat-message-nav--dropdown {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.chat-message-nav__trigger {
  width: 28px;
  height: 28px;
  padding: 0;
  display: inline-grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease;
}

.chat-message-nav__trigger:hover,
.chat-message-nav__trigger.is-open {
  background: var(--surface-2);
  border-color: var(--line-2);
  color: var(--ink-2);
}

.chat-message-nav__panel {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 30;
  width: min(260px, 72vw);
  max-height: min(320px, 50vh);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line);
  border-radius: var(--r);
  background: var(--bg);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}

.chat-message-nav__head {
  flex: none;
  padding: 8px 12px 6px;
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.04em;
  color: var(--muted);
  border-bottom: 1px solid var(--line);
}

.chat-message-nav__list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.chat-message-nav__item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: none;
  border-radius: var(--r-sm);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.chat-message-nav__item:hover {
  background: var(--surface-2);
}

.chat-message-nav__item.is-active {
  background: var(--blue-soft);
}

.chat-message-nav__index {
  flex: none;
  width: 18px;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--muted-2);
  text-align: center;
}

.chat-message-nav__item.is-active .chat-message-nav__index {
  color: var(--blue-press);
}

.chat-message-nav__preview {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  line-height: 1.45;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-message-nav__item.is-active .chat-message-nav__preview {
  color: var(--ink);
  font-weight: 550;
}

.chat-message-nav-panel-enter-active,
.chat-message-nav-panel-leave-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}

.chat-message-nav-panel-enter-from,
.chat-message-nav-panel-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
</style>
