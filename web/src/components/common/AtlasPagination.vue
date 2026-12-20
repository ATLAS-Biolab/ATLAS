<template>
  <div
    v-if="total > 0"
    class="atlas-pagination"
    :class="{ compact }"
    role="navigation"
    :aria-label="t('common.pagination')"
  >
    <span v-if="!compact" class="pag-total">{{ t("common.pageTotalData", { total }) }}</span>

    <div v-if="showSizeChanger" class="pag-size">
      <AtlasSelect
        :model-value="String(pageSize)"
        :options="sizeOptions"
        size="sm"
        @update:model-value="onPageSizeChange"
      />
    </div>

    <div class="pag-nav">
      <button
        type="button"
        class="pag-icon"
        :disabled="page <= 1"
        :aria-label="t('common.prevPage')"
        :title="t('common.prevPage')"
        @click="go(page - 1)"
      >
        <AtlasIcon name="i-chevron-r" size="sm" class="chev-prev" />
      </button>

      <button
        v-for="item in pageItems"
        :key="item"
        type="button"
        class="pag-num"
        :class="{ active: item === page }"
        :aria-current="item === page ? 'page' : undefined"
        @click="go(item)"
      >
        {{ item }}
      </button>

      <button
        type="button"
        class="pag-icon"
        :disabled="page >= totalPages"
        :aria-label="t('common.nextPage')"
        :title="t('common.nextPage')"
        @click="go(page + 1)"
      >
        <AtlasIcon name="i-chevron-r" size="sm" />
      </button>
    </div>

    <div v-if="!compact" class="pag-jump">
      <span>{{ t("common.jumpTo") }}</span>
      <input
        v-model="jumpInput"
        class="pag-jump-input"
        type="text"
        inputmode="numeric"
        :aria-label="t('common.jumpTo')"
        @keydown.enter.prevent="commitJump"
        @blur="commitJump"
      />
      <span>{{ t("common.pageOf", { pages: totalPages }) }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import { t } from "@/i18n";
import { buildPageWindow } from "@/lib/pagination";

const props = withDefaults(
  defineProps<{
    /** 当前页（从 1 开始） */
    page: number;
    /** 每页条数 */
    pageSize: number;
    /** 总条数 */
    total: number;
    /** 可选每页条数 */
    pageSizeOptions?: number[];
    /** 页码窗口宽度；只显示当前页附近，宽度固定 */
    windowSize?: number;
    /** 窄栏：隐藏总数与跳转，只留每页条数 + 附近页码 */
    compact?: boolean;
    /** 是否展示每页条数选择器（用户侧固定 10 条时关闭） */
    showSizeChanger?: boolean;
  }>(),
  {
    pageSizeOptions: () => [10, 20, 50, 100],
    windowSize: 5,
    compact: false,
    showSizeChanger: true,
  },
);

const emit = defineEmits<{
  "update:page": [page: number];
  "update:pageSize": [pageSize: number];
  change: [payload: { page: number; pageSize: number }];
}>();

const jumpInput = ref(String(props.page));

const totalPages = computed(() => Math.max(1, Math.ceil(props.total / props.pageSize)));

const sizeOptions = computed(() =>
  props.pageSizeOptions.map((n) => ({
    value: String(n),
    label: t("common.pageSizeLabel", { n }),
  })),
);

const pageItems = computed(() =>
  buildPageWindow(props.page, totalPages.value, props.windowSize),
);

watch(
  () => props.page,
  (value) => {
    jumpInput.value = String(value);
  },
);

watch(totalPages, (pages) => {
  if (props.page > pages) {
    emitPage(pages);
  }
});

function clampPage(value: number): number {
  if (!Number.isFinite(value)) return props.page;
  return Math.min(Math.max(1, Math.trunc(value)), totalPages.value);
}

function emitPage(next: number) {
  const page = clampPage(next);
  if (page === props.page) {
    jumpInput.value = String(page);
    return;
  }
  emit("update:page", page);
  emit("change", { page, pageSize: props.pageSize });
  jumpInput.value = String(page);
}

function go(next: number) {
  emitPage(next);
}

function onPageSizeChange(value: string) {
  const size = Number(value);
  if (!Number.isFinite(size) || size <= 0 || size === props.pageSize) return;
  emit("update:pageSize", size);
  // 改每页条数后回到第 1 页，避免落在空页
  emit("update:page", 1);
  emit("change", { page: 1, pageSize: size });
  jumpInput.value = "1";
}

function commitJump() {
  const raw = jumpInput.value.trim();
  if (!raw) {
    jumpInput.value = String(props.page);
    return;
  }
  const next = Number(raw);
  if (!Number.isFinite(next)) {
    jumpInput.value = String(props.page);
    return;
  }
  emitPage(next);
}

</script>

<style scoped>
.atlas-pagination {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  justify-content: flex-end;
  gap: 0.5rem;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  overflow: hidden;
  container-type: inline-size;
  font-size: 0.82rem;
  color: var(--ink-2);
  user-select: none;
}

.atlas-pagination.compact {
  justify-content: space-between;
}

.pag-total {
  flex: none;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.pag-size {
  flex: none;
  width: 6.75rem;
}

.pag-size :deep(.atlas-select-root) {
  width: 100%;
}

.pag-nav {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 0.3rem;
}

.pag-icon,
.pag-num {
  display: inline-grid;
  place-items: center;
  min-width: 1.9rem;
  height: 1.9rem;
  padding: 0 0.35rem;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg);
  color: var(--ink-2);
  font: inherit;
  font-size: 0.8rem;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease,
    border-color 0.15s ease;
}

.pag-icon {
  width: 1.9rem;
  padding: 0;
}

.pag-icon:hover:not(:disabled),
.pag-num:hover:not(.active) {
  color: var(--blue);
  border-color: var(--blue-line);
  background: var(--blue-soft);
}

.pag-icon:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.pag-num.active {
  color: #fff;
  background: var(--blue);
  border-color: var(--blue);
  font-weight: 600;
}

.atlas-pagination.compact .pag-size {
  width: 6.1rem;
}

.atlas-pagination.compact .pag-nav {
  flex: 1 1 auto;
  min-width: 0;
  justify-content: flex-end;
}

.chev-prev {
  transform: rotate(180deg);
}

.pag-jump {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 0.4rem;
  padding: 0.2rem 0.55rem;
  border-radius: var(--r-sm, 8px);
  background: var(--surface-2, #f7f8fa);
  color: var(--muted);
  white-space: nowrap;
}

.pag-jump-input {
  width: 2.4rem;
  height: 1.7rem;
  border: 1px solid var(--line);
  border-radius: calc(var(--r-sm, 8px) - 2px);
  background: var(--bg);
  color: var(--ink);
  font: inherit;
  font-size: 0.8rem;
  font-variant-numeric: tabular-nums;
  text-align: center;
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.pag-jump-input:focus {
  border-color: var(--blue-line);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--blue) 16%, transparent);
}

/* 容器变窄时丢掉「共 N 条」和「跳至」，只留每页条数 + 页码 */
@container (max-width: 640px) {
  .pag-total,
  .pag-jump {
    display: none;
  }
}
</style>
