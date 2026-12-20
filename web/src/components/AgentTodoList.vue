<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import type { TodoItem, TodoStatus } from "@/composables/useTodos";
import { t } from "@/i18n";

defineOptions({ inheritAttrs: false });

const props = defineProps<{
  items: TodoItem[];
}>();

const expanded = ref(false);
const baseId = useId();
const triggerId = `${baseId}-trigger`;
const contentId = `${baseId}-content`;

const displayItems = computed(() => props.items.filter((item) => item.status !== "cancelled"));
const completedCount = computed(
  () => displayItems.value.filter((item) => item.status === "completed").length,
);
const allCompleted = computed(
  () => displayItems.value.length > 0 && completedCount.value === displayItems.value.length,
);
const visible = computed(() => displayItems.value.length > 0 && !allCompleted.value);

watch(visible, (show) => {
  if (!show) expanded.value = false;
});

function statusLabel(status: TodoStatus): string {
  if (status === "in_progress") return t("chat.composer.todoActive");
  if (status === "completed") return t("chat.composer.todoDone");
  return t("chat.composer.todoPending");
}

function toggle() {
  expanded.value = !expanded.value;
}
</script>

<template>
  <section
    v-if="visible"
    class="agent-todo"
    :aria-label="t('chat.composer.todoTitle')"
    v-bind="$attrs"
  >
    <button
      :id="triggerId"
      type="button"
      class="agent-todo__head"
      :aria-expanded="expanded"
      :aria-controls="contentId"
      :title="expanded ? t('chat.composer.collapseTodo') : t('chat.composer.expandTodo')"
      @click="toggle"
    >
      <span class="agent-todo__lead" :class="{ 'is-done': allCompleted }" aria-hidden="true">
        <svg v-if="allCompleted" viewBox="0 0 24 24" class="agent-todo__glyph agent-todo__glyph--done">
          <circle cx="12" cy="12" r="8.5" fill="currentColor" />
          <path
            d="M8.4 12.2 10.8 14.6 15.8 9.4"
            fill="none"
            stroke="#fff"
            stroke-width="1.9"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        <AtlasIcon v-else name="i-checklist" size="sm" class="agent-todo__glyph" />
      </span>
      <span class="agent-todo__title">{{ t("chat.composer.todoTitle") }}</span>
      <span class="agent-todo__count" :class="{ 'is-done': allCompleted }">
        <span class="agent-todo__sr">
          {{ t("chat.composer.todoProgress", { done: completedCount, total: displayItems.length }) }}
        </span>
        <span class="agent-todo__count-value" aria-hidden="true">{{ completedCount }}/{{ displayItems.length }}</span>
      </span>
      <span class="agent-todo__chev" :class="{ 'is-open': expanded }" aria-hidden="true">
        <AtlasIcon name="i-chevron" size="xs" />
      </span>
    </button>

    <div
      :id="contentId"
      class="agent-todo__panel"
      :class="{ 'is-open': expanded }"
      role="region"
      :aria-labelledby="triggerId"
      :aria-hidden="expanded ? undefined : true"
      :inert="!expanded"
    >
      <div class="agent-todo__clip">
        <ol class="agent-todo__list" aria-live="polite">
          <li
            v-for="item in displayItems"
            :key="item.id"
            class="agent-todo__item"
            :class="`is-${item.status}`"
          >
            <span class="agent-todo__mark" :class="`is-${item.status}`" aria-hidden="true">
              <svg v-if="item.status === 'completed'" viewBox="0 0 24 24" class="agent-todo__glyph agent-todo__glyph--done">
                <circle cx="12" cy="12" r="8.5" fill="currentColor" />
                <path
                  d="M8.4 12.2 10.8 14.6 15.8 9.4"
                  fill="none"
                  stroke="#fff"
                  stroke-width="1.9"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                />
              </svg>
              <svg v-else-if="item.status === 'in_progress'" viewBox="0 0 24 24" class="agent-todo__glyph agent-todo__glyph--spin">
                <circle cx="12" cy="12" r="8.5" fill="none" stroke="currentColor" stroke-width="1.75" opacity="0.28" />
                <circle
                  cx="12"
                  cy="12"
                  r="8.5"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.75"
                  stroke-linecap="round"
                  stroke-dasharray="14 40"
                />
              </svg>
              <svg v-else viewBox="0 0 24 24" class="agent-todo__glyph">
                <circle
                  cx="12"
                  cy="12"
                  r="8.5"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.75"
                  stroke-linecap="round"
                  stroke-dasharray="2.4 3.2"
                />
              </svg>
            </span>
            <span class="agent-todo__sr">{{ statusLabel(item.status) }}</span>
            <span class="agent-todo__item-title" :title="item.title">{{ item.title }}</span>
          </li>
        </ol>
      </div>
    </div>
  </section>
</template>

<style scoped>
.agent-todo {
  /* 只留上边和两侧的线，底边交给输入框上沿。
     外层不裁切：消息比这条窄条更宽，裁切框会把两侧的字一起切掉。 */
  display: flex;
  flex-direction: column-reverse;
  box-sizing: border-box;
  overflow: visible;
  border: 1px solid color-mix(in srgb, var(--ink) 12%, transparent);
  border-bottom: 0;
  border-radius: 10px 10px 0 0;
  background: color-mix(in srgb, var(--ink) 4%, transparent);
  color: var(--ink);
}

.agent-todo__head {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  min-height: 26px;
  margin: 0;
  padding: 0 8px 0 8px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.agent-todo__head:hover {
  background: color-mix(in srgb, var(--ink) 4%, transparent);
}

.agent-todo__head:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 2px var(--blue);
}

.agent-todo__lead,
.agent-todo__mark {
  display: grid;
  flex: none;
  place-items: center;
  color: var(--muted);
}

.agent-todo__lead {
  width: 16px;
  height: 16px;
}

.agent-todo__lead .agent-todo__glyph {
  width: 14px;
  height: 14px;
}

.agent-todo__lead.is-done,
.agent-todo__mark.is-completed,
.agent-todo__count.is-done {
  color: var(--blue);
}

.agent-todo__lead.is-done .agent-todo__glyph {
  width: 14px;
  height: 14px;
}

.agent-todo__mark .agent-todo__glyph {
  width: 20px;
  height: 20px;
}

.agent-todo__mark.is-in_progress {
  color: var(--ink);
}

.agent-todo__glyph {
  display: block;
}

.agent-todo__glyph--spin {
  transform-origin: center;
  animation: agent-todo-spin 1.1s linear infinite;
}

.agent-todo__title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  font-weight: 500;
  line-height: 16px;
  color: color-mix(in srgb, var(--ink) 90%, transparent);
  white-space: nowrap;
  text-overflow: ellipsis;
}

.agent-todo__count {
  flex: none;
  color: var(--muted);
  font-size: 12px;
  font-weight: 550;
  font-variant-numeric: tabular-nums;
  line-height: 16px;
}

.agent-todo__chev {
  display: grid;
  flex: none;
  width: 12px;
  height: 12px;
  place-items: center;
  color: color-mix(in srgb, var(--muted) 70%, transparent);
  transition: transform 0.22s var(--ease-out);
}

.agent-todo__head:hover .agent-todo__chev {
  color: var(--muted);
}

.agent-todo__chev svg {
  width: 12px;
  height: 12px;
}

.agent-todo__chev.is-open {
  transform: rotate(180deg);
}

.agent-todo__panel {
  display: grid;
  grid-template-rows: 0fr;
  /* 圆角和裁切只作用在列表上，不扩到组件外面的正文。 */
  overflow: hidden;
  border-radius: 9px 9px 0 0;
  transition: grid-template-rows 0.24s var(--ease-out);
}

.agent-todo__panel.is-open {
  grid-template-rows: 1fr;
}

.agent-todo__clip {
  min-height: 0;
  overflow: hidden;
}

.agent-todo__list {
  max-height: 248px;
  margin: 0;
  padding: 4px 8px 6px;
  overflow: auto;
  list-style: none;
  scrollbar-width: thin;
  scrollbar-color: var(--line-strong) transparent;
}

.agent-todo__item {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 36px;
  padding: 4px 6px;
  border-radius: 10px;
}

.agent-todo__item-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 14px;
  line-height: 20px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.agent-todo__item.is-pending .agent-todo__item-title {
  color: color-mix(in srgb, var(--muted) 88%, transparent);
}

.agent-todo__item.is-in_progress .agent-todo__item-title {
  color: var(--ink);
}

.agent-todo__item.is-completed .agent-todo__item-title {
  color: color-mix(in srgb, var(--muted) 75%, transparent);
  text-decoration: line-through;
  text-decoration-color: var(--blue);
}

.agent-todo__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@keyframes agent-todo-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .agent-todo__panel,
  .agent-todo__chev,
  .agent-todo__glyph--spin {
    transition: none;
    animation: none;
  }
}
</style>
