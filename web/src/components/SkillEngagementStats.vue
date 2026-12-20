<script setup lang="ts">
import { computed } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import { formatCount } from "@/lib/formatNumber";

const props = defineProps<{
  copies?: number;
  stars?: number;
  starred?: boolean;
}>();

const items = computed(() => {
  const out: Array<{
    key: string;
    icon: string;
    value: number;
    label: string;
    hint: string;
    active?: boolean;
  }> = [];
  if (props.copies !== undefined) {
    out.push({
      key: "copies",
      icon: "i-copy",
      value: props.copies,
      label: t("portal.skills.copyCount", { n: formatCount(props.copies) }),
      hint: t("portal.skills.copyCountHint"),
    });
  }
  if (props.stars !== undefined) {
    out.push({
      key: "stars",
      icon: "i-star",
      value: props.stars,
      label: t("portal.skills.starCount", { n: formatCount(props.stars) }),
      hint: t("portal.skills.starCountHint"),
      active: Boolean(props.starred),
    });
  }
  return out;
});
</script>

<template>
  <div v-if="items.length" class="sk-stats">
    <span
      v-for="item in items"
      :key="item.key"
      class="sk-stat"
      :class="{ active: item.active }"
      :title="item.hint"
      :aria-label="item.label"
    >
      <AtlasIcon :name="item.icon" size="sm" />
      <span class="sk-stat-n">{{ formatCount(item.value) }}</span>
    </span>
  </div>
</template>

<style scoped>
.sk-stats {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  color: var(--muted, #64748b);
}

.sk-stat {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
}

.sk-stat-n {
  font-variant-numeric: tabular-nums;
}

.sk-stat.active {
  color: var(--ink, #0f172a);
}

.sk-stat.active :deep(.ico) {
  fill: currentColor;
}
</style>
