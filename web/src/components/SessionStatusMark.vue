<template>
  <RunningBadge v-if="running" />
  <i
    v-else-if="mark"
    class="sess-status"
    :data-tone="mark.tone"
    :aria-label="label"
  />
</template>

<script setup lang="ts">
import { computed } from "vue";
import RunningBadge from "@/components/RunningBadge.vue";
import { t } from "@/i18n";
import { endingIsSeen, listOutcome, rowActivity } from "@/lib/sessionActivity";
import { usePinnedUnread, useSeenRuns } from "@/lib/sessionActivitySeen";

const props = defineProps<{
  sessionId: string;
  running?: boolean;
  current?: boolean;
  activity?: string | null;
  runId?: string | null;
  unseen?: boolean;
  settled?: string | null;
  settledRunId?: string | null;
}>();

const seenRuns = useSeenRuns();
const pinnedUnread = usePinnedUnread();

const resolvedActivity = computed(() =>
  rowActivity(props.settled, props.settledRunId, props.activity, props.runId),
);
const resolvedRunId = computed(() =>
  props.settledRunId && props.settledRunId !== props.runId
    ? props.settledRunId
    : props.settledRunId || props.runId,
);
const mark = computed(() =>
  listOutcome(resolvedActivity.value, {
    seen: endingIsSeen({
      current: props.current,
      pinnedUnread: Boolean(pinnedUnread.value[props.sessionId]),
      runId: resolvedRunId.value,
      listedRunId: props.runId,
      listedUnseen: props.unseen,
      rememberedRunId: seenRuns.value[props.sessionId],
    }),
    pinnedUnread: Boolean(pinnedUnread.value[props.sessionId]),
  }),
);
const label = computed(() => (mark.value ? t(`runtime.outcome.${mark.value.key}`) : ""));
</script>

<style scoped>
.sess-status {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
}
.sess-status[data-tone="done"] {
  color: var(--blue);
}
.sess-status[data-tone="wait"] {
  color: var(--warn);
}
.sess-status[data-tone="bad"] {
  color: var(--err);
}
</style>
