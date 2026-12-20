<template>
  <div class="collapsible-text">
    <!-- 注意：MarkdownMessage 是多根组件且 inheritAttrs:false，父级 scoped 样式
         的 data-v 不会落到它的渲染节点上，不能把布局样式打在 class 透传上。
         必须用它自己的容器 div 控宽，再 :deep 进去。 -->
    <div v-if="markdown" class="md-wrap" :class="{ 'muted-md': muted }">
      <MarkdownMessage :content="shown" :interactive="false" />
    </div>
    <p v-else-if="prose" class="prose" :class="{ 'muted-prose': muted }">{{ shown }}</p>
    <pre v-else class="code">{{ shown }}</pre>
    <button v-if="overflow" type="button" class="toggle-btn" @click="expanded = !expanded">
      {{ expanded ? t("admin.drawer.collapse") : t("admin.drawer.expandAll", { chars: formatCount(content.length) }) }}
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";

const props = withDefaults(
  defineProps<{
    content: string;
    /** 折叠时保留的字符数 */
    limit?: number;
    /** 按 Markdown 渲染，否则用 <pre> 或正文纯文本 */
    markdown?: boolean;
    /** 纯文本以常规正文样式渲染（用于用户提问等非代码内容） */
    prose?: boolean;
    /** 长内容默认展开（最终回复）还是折叠（推理过程） */
    defaultExpanded?: boolean;
    muted?: boolean;
  }>(),
  { limit: 500, markdown: true, prose: false, defaultExpanded: false, muted: false },
);

const expanded = ref(props.defaultExpanded);
watch(
  [() => props.content, () => props.defaultExpanded],
  () => {
    expanded.value = props.defaultExpanded;
  },
);

const overflow = computed(() => props.content.length > props.limit);
const shown = computed(() =>
  !overflow.value || expanded.value ? props.content : props.content.slice(0, props.limit) + "…",
);
</script>

<style scoped>
.collapsible-text {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.4rem;
  min-width: 0;
  max-width: 100%;
}

.md-wrap {
  /* 本组件模板内的元素，scoped 样式可靠生效。作为 flex 子项必须显式
     min-width:0 + stretch，否则 min-width:auto 会让宽度锁死在内容的
     min-content（nowrap 表格可达两千多 px），把滚动带到外层。 */
  align-self: stretch;
  min-width: 0;
  max-width: 100%;
}

.md-wrap :deep(.markdown-body) {
  width: 100%;
  min-width: 0;
}

.md-wrap.muted-md :deep(.markdown-body) {
  color: var(--muted);
}

.prose {
  margin: 0;
  width: 100%;
  font-size: 14px;
  line-height: 1.65;
  color: var(--ink);
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
}

.prose.muted-prose {
  color: var(--muted);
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

.toggle-btn {
  flex: none;
  border: none;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 0.76rem;
  color: var(--blue);
  cursor: pointer;
}

.toggle-btn:hover {
  text-decoration: underline;
}
</style>
