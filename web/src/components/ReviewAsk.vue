<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import { t } from "@/i18n";

const emit = defineEmits<{
  direct: [];
  submit: [focus: string];
  close: [];
}>();

const rootRef = ref<HTMLElement | null>(null);
const inputRef = ref<HTMLInputElement | null>(null);
const mode = ref<"menu" | "target">("menu");
const text = ref("");

const items = computed<AtlasMenuItem[]>(() => [
  { id: "target", label: t("chat.review.enterTarget"), icon: "i-pencil" },
  { id: "direct", label: t("chat.review.reviewNow"), icon: "i-review" },
]);

function onSelect(id: string) {
  if (id === "direct") {
    emit("direct");
    return;
  }
  mode.value = "target";
  void nextTick(() => inputRef.value?.focus());
}

function submit() {
  const focus = text.value.trim();
  if (!focus) return;
  emit("submit", focus);
}

function onOutside(event: PointerEvent) {
  const root = rootRef.value;
  if (root && event.target instanceof Node && root.contains(event.target)) return;
  emit("close");
}

onMounted(() => window.addEventListener("pointerdown", onOutside));
onUnmounted(() => window.removeEventListener("pointerdown", onOutside));
</script>

<template>
  <div ref="rootRef" class="review-ask" data-testid="review-ask" @pointerdown.stop>
    <AtlasMenu v-if="mode === 'menu'" :items="items" @select="onSelect" />
    <form v-else class="review-target" @submit.prevent="submit">
      <input
        ref="inputRef"
        v-model="text"
        class="review-target-input"
        type="text"
        maxlength="500"
        enterkeyhint="send"
        :placeholder="t('chat.review.targetPlaceholder')"
        :aria-label="t('chat.review.enterTarget')"
        data-testid="review-target-input"
      />
      <button
        type="submit"
        class="review-target-send"
        :disabled="!text.trim()"
        :aria-label="t('chat.review.targetSubmit')"
        data-testid="review-target-submit"
      >
        <AtlasIcon name="i-paper-plane" class="review-target-send-ic" />
      </button>
    </form>
  </div>
</template>

<style scoped>
.review-ask {
  position: absolute;
  left: 0;
  bottom: calc(100% + 4px);
  z-index: 2;
  width: max-content;
}
.review-ask :deep(.atlas-menu) {
  min-width: 188px;
  gap: 2px;
  padding: 4px;
  border-radius: 14px;
}
.review-ask :deep(.atlas-menu [role="menuitem"]) {
  width: 100%;
  min-height: 32px;
  gap: 8px;
  padding: 4px 10px;
  border-radius: 10px;
  font-size: 14px;
  line-height: 1.4;
}
.review-target {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 320px;
  max-width: 100%;
  box-sizing: border-box;
  padding: 6px 6px 6px 14px;
  border: 0;
  border-radius: 22px;
  background: var(--composer-bg, var(--bg));
  box-shadow:
    0 0 2px color-mix(in srgb, var(--ink) 8%, transparent),
    0 2px 8px color-mix(in srgb, var(--ink) 6%, transparent);
}
.review-target-input {
  appearance: none;
  -webkit-appearance: none;
  flex: 1;
  min-width: 0;
  height: 24px;
  margin: 0;
  padding: 0;
  border: none;
  border-radius: 0;
  outline: none;
  box-shadow: none;
  background: transparent;
  color: var(--ink);
  font-family: inherit;
  font-size: 15px;
  line-height: 1.625;
}
.review-target-input:focus,
.review-target-input:focus-visible {
  outline: none;
  border: none;
  box-shadow: none;
}
.review-target-input::placeholder {
  color: var(--muted-2);
}
.review-target-send {
  width: 36px;
  height: 36px;
  padding: 0;
  flex: none;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 50%;
  background: var(--blue, #2f5bea);
  color: #fff;
  cursor: pointer;
  transition: transform 0.15s ease, background 0.15s ease, opacity 0.15s ease;
}
.review-target-send:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.review-target-send:not(:disabled):hover {
  background: var(--blue-press, #2347c4);
  transform: scale(1.02);
}
.review-target-send:not(:disabled):active {
  transform: scale(0.98);
}
.review-target-send-ic {
  width: 20px;
  height: 20px;
}
</style>
