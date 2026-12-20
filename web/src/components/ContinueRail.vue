<template>
  <section
    class="continue-rail"
    :class="`continue-rail--${rail.kind}`"
    :aria-label="heading"
  >
    <button
      type="button"
      class="continue-rail-head"
      :aria-expanded="open"
      @click="open = !open"
    >
      <AtlasIcon :name="icon" class="continue-rail-ic" />
      <span class="continue-rail-title">{{ heading }}</span>
      <AtlasIcon
        name="i-chevron"
        class="continue-rail-chev"
        :class="{ open }"
        size="sm"
      />
    </button>
    <ul v-if="open" class="continue-rail-list">
      <li v-for="(item, idx) in rail.items" :key="`${idx}-${item}`">
        <button
          type="button"
          class="continue-rail-item"
          :class="{ choose: rail.kind === 'choose' }"
          :title="t('chat.continueRail.send', { label: item })"
          @click="$emit('pick', item)"
        >
          <span v-if="rail.kind === 'choose'" class="continue-rail-num" aria-hidden="true">{{
            idx + 1
          }}</span>
          <span class="continue-rail-label">{{ item }}</span>
        </button>
      </li>
    </ul>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";
import type { ContinueRail } from "@/lib/continueRail";

const props = defineProps<{
  rail: ContinueRail;
}>();

defineEmits<{
  pick: [value: string];
}>();

const open = ref(true);

const heading = computed(() =>
  props.rail.kind === "choose"
    ? t("chat.continueRail.choose")
    : t("chat.continueRail.continue"),
);

const icon = computed(() => (props.rail.kind === "choose" ? "i-branch" : "i-spark"));
</script>

<style scoped>
.continue-rail {
  margin: 1rem 0 0.15rem;
  animation: continue-rail-in 280ms var(--ease-out, ease) both;
}
.continue-rail-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  margin: 0;
  padding: 2px 8px 4px;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 0.01em;
  cursor: pointer;
  text-align: left;
}
.continue-rail-head:hover {
  color: var(--ink-2);
}
.continue-rail-ic {
  flex: none;
  color: var(--blue);
}
.continue-rail--choose .continue-rail-ic {
  color: var(--muted);
}
.continue-rail-title {
  min-width: 0;
}
/* Chevron trails the label instead of the far edge — nothing frames the rail now. */
.continue-rail-chev {
  flex: none;
  margin-right: auto;
  color: var(--muted-2);
  transition: transform 0.16s ease;
}
.continue-rail-chev.open {
  transform: rotate(180deg);
}
.continue-rail-list {
  list-style: none;
  margin: 2px 0 0;
  padding: 0;
}
.continue-rail-list > li {
  animation: continue-rail-in 260ms var(--ease-out, ease) both;
}
.continue-rail-list > li:nth-child(1) {
  animation-delay: 50ms;
}
.continue-rail-list > li:nth-child(2) {
  animation-delay: 105ms;
}
.continue-rail-list > li:nth-child(3) {
  animation-delay: 160ms;
}
.continue-rail-list > li:nth-child(n + 4) {
  animation-delay: 215ms;
}
.continue-rail-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  margin: 0;
  padding: 7px 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  line-height: 1.55;
  text-align: left;
  cursor: pointer;
  transition:
    background var(--dur-1, 110ms) ease,
    color var(--dur-1, 110ms) ease;
}
.continue-rail-item:hover {
  background: color-mix(in srgb, var(--ink) 5%, transparent);
  color: var(--ink);
}
.continue-rail-item:focus-visible {
  outline: 2px solid var(--blue);
  outline-offset: 1px;
}
.continue-rail-num {
  flex: none;
  width: 1.25rem;
  height: 1.25rem;
  margin-top: 1px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--ink) 7%, transparent);
  color: var(--muted);
  font-size: 12px;
  font-weight: 700;
  line-height: 1.25rem;
  text-align: center;
}
.continue-rail-label {
  min-width: 0;
  flex: 1;
  overflow-wrap: anywhere;
}

@keyframes continue-rail-in {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}
@media (prefers-reduced-motion: reduce) {
  .continue-rail,
  .continue-rail-list > li {
    animation: none;
  }
}
</style>
