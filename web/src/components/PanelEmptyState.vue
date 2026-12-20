<template>
  <div class="panel-empty">
    <div class="panel-empty-icon" aria-hidden="true">
      <AtlasIcon :name="icon" size="lg" />
    </div>
    <h3>{{ title }}</h3>
    <p v-if="description">{{ description }}</p>
  </div>
</template>

<script setup lang="ts">
import AtlasIcon from "@/components/common/AtlasIcon.vue";

defineProps<{
  icon: string;
  title: string;
  description?: string;
}>();
</script>

<style scoped>
/* Match PreviewPane empty / unsupported state. */
.panel-empty {
  flex: 1;
  min-height: 10rem;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  margin: auto;
  padding: 1.5rem 1rem;
  max-width: 18rem;
  color: var(--muted, var(--atlas-fg-subtle));
}
.panel-empty-icon {
  width: 48px;
  height: 48px;
  margin: 0 auto 14px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  color: var(--ink-2, #3a3d44);
  background: var(--surface-2, #f4f5f7);
  border: 1px solid var(--line, #ebecf0);
}
.panel-empty h3 {
  margin: 0 0 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink, var(--atlas-fg));
}
.panel-empty p {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
}
</style>
