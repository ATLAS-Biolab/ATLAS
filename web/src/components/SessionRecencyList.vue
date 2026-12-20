<script setup lang="ts">
import { computed } from "vue";
import { t } from "@/i18n";
import { groupSessionsByRecency, type SessionRecencyGroup } from "@/lib/sessionGroups";
import type { ChatSessionItem } from "@/types/session";

const props = defineProps<{
  sessions: ChatSessionItem[];
}>();

defineSlots<{
  default(props: { session: ChatSessionItem }): unknown;
}>();

function labelFor(group: SessionRecencyGroup): string {
  if (group.kind === "month") return group.yearMonth || "";
  if (group.kind === "today") return t("chat.shell.groupToday");
  if (group.kind === "yesterday") return t("chat.shell.groupYesterday");
  if (group.kind === "last7") return t("chat.shell.groupLast7");
  return t("chat.shell.groupLast30");
}

const groups = computed(() =>
  groupSessionsByRecency(props.sessions).map((group) => ({
    ...group,
    label: labelFor(group),
  })),
);
</script>

<template>
  <section v-for="group in groups" :key="group.id" class="session-group">
    <h3 class="session-group-label">{{ group.label }}</h3>
    <template v-for="session in group.sessions" :key="session.id">
      <slot :session="session" />
    </template>
  </section>
</template>

<style scoped>
.session-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  width: 100%;
}
.session-group-label {
  margin: 14px 12px 6px;
  padding: 0;
  font-size: 13.5px;
  font-weight: 650;
  line-height: 1.3;
  color: var(--ink-2, var(--atlas-fg));
}
.session-group:first-child .session-group-label {
  margin-top: 6px;
}
</style>
