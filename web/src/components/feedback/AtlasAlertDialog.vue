<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="atlas-alert-backdrop"
      :class="`atlas-alert-backdrop--${backdrop}`"
      @mousedown.self="onBackdrop"
      @pointerdown.stop
    >
      <div class="atlas-alert-container" data-placement="auto">
        <div
          class="atlas-alert-dialog"
          role="alertdialog"
          aria-modal="true"
          tabindex="-1"
          :aria-label="title"
          ref="dialogRef"
          @keydown="onKeydown"
        >
          <button class="atlas-alert-close" type="button" :aria-label="t('common.close')" @click="emit('cancel')">
            ×
          </button>
          <div class="atlas-alert-header">
            <div class="atlas-alert-icon" :class="`atlas-alert-icon--${status}`" aria-hidden="true">
              <AtlasIcon :name="iconName" />
            </div>
            <h3 class="atlas-alert-heading">{{ title }}</h3>
          </div>
          <div class="atlas-alert-body">
            <slot />
          </div>
          <div class="atlas-alert-footer">
            <button v-if="cancelLabel" class="atlas-alert-btn atlas-alert-btn--tertiary" type="button" :disabled="busy" @click="emit('cancel')">
              {{ cancelLabel }}
            </button>
            <button
              class="atlas-alert-btn"
              :class="confirmVariant === 'danger' ? 'atlas-alert-btn--danger' : 'atlas-alert-btn--primary'"
              type="button"
              :disabled="busy || confirmDisabled"
              @click="emit('confirm')"
            >
              {{ confirmLabel }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { t } from "@/i18n";

const props = withDefaults(defineProps<{
  open: boolean;
  title: string;
  status?: "default" | "accent" | "success" | "warning" | "danger";
  confirmLabel: string;
  cancelLabel?: string;
  confirmVariant?: "primary" | "danger";
  backdrop?: "opaque" | "transparent";
  busy?: boolean;
  confirmDisabled?: boolean;
  dismissible?: boolean;
}>(), {
  status: "danger",
  confirmVariant: "danger",
  backdrop: "opaque",
  busy: false,
  confirmDisabled: false,
  dismissible: false,
  cancelLabel: "",
});

const emit = defineEmits<{
  confirm: [];
  cancel: [];
}>();

const dialogRef = ref<HTMLElement | null>(null);

const ICON_NAMES = {
  default: "i-status-info",
  accent: "i-status-info",
  success: "i-status-success",
  warning: "i-status-warning",
  danger: "i-status-error",
} as const;

const iconName = computed(() => ICON_NAMES[props.status]);

watch(() => props.open, async (open) => {
  if (!open) return;
  document.body.classList.add("atlas-dialog-open");
  await nextTick();
  dialogRef.value?.focus();
}, { immediate: true });

watch(() => props.open, (open) => {
  if (!open) document.body.classList.remove("atlas-dialog-open");
});

onUnmounted(() => {
  if (props.open) document.body.classList.remove("atlas-dialog-open");
});

function onBackdrop() {
  if (props.dismissible) emit("cancel");
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape") {
    event.preventDefault();
    if (props.dismissible) emit("cancel");
  }
}
</script>
