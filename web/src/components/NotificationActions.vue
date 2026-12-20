<script setup lang="ts">
import { ref } from "vue";
import { performNotificationAction } from "@/composables/useNotifications";
import { t, tEnum } from "@/i18n";
import type { NotificationActionView } from "@/stores/notifications";

const props = defineProps<{ id: string; view: NotificationActionView }>();
const emit = defineEmits<{ update: [view: NotificationActionView] }>();

const busy = ref<string | null>(null);
const error = ref("");

async function run(actionId: string) {
  if (busy.value) return;
  busy.value = actionId;
  error.value = "";
  try {
    emit("update", await performNotificationAction(props.id, actionId, !props.view.read));
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("notification.actionFailed");
  } finally {
    busy.value = null;
  }
}
</script>

<template>
  <div v-if="view.state || view.actions?.length" class="ntf-acts">
    <span v-if="view.state" class="ntf-acts-state" :data-state="view.state">
      {{ tEnum("notification.states", view.state) }}
    </span>
    <template v-else>
      <button
        v-for="action in view.actions"
        :key="action.id"
        type="button"
        class="atlas-btn ntf-act-btn"
        :class="action.tone === 'primary' ? 'atlas-btn-primary' : 'atlas-btn-ghost'"
        :disabled="busy !== null"
        @click.stop="run(action.id)"
      >
        {{ busy === action.id ? t("common.processing") : tEnum("notification.actions", action.id) }}
      </button>
    </template>
    <span v-if="error" class="ntf-acts-error">{{ error }}</span>
  </div>
</template>

<style scoped>
.ntf-acts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}

.ntf-act-btn {
  padding: 0.25rem 0.7rem;
  font-size: 0.78rem;
}

.ntf-acts-state {
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  background: var(--surface-2, var(--atlas-bg-muted));
  color: var(--muted, var(--atlas-fg-muted));
  font-size: 0.75rem;
}

.ntf-acts-state[data-state="approved"] {
  background: var(--atlas-accent-muted, var(--blue-soft));
  color: var(--atlas-accent, var(--blue));
}

.ntf-acts-error {
  color: var(--err, var(--atlas-danger));
  font-size: 0.78rem;
}
</style>
