<template>
  <div v-if="block.kind === 'feedback.quick_pick'" class="feedback quick-pick">
    <p class="feedback-prompt">{{ block.payload.prompt || t("chat.ui.choose") }}</p>
    <div class="feedback-actions">
      <button
        v-for="opt in quickPick"
        :key="opt"
        type="button"
        class="fb-btn fb-btn-option"
        @click="emit('feedback', opt)"
      >
        {{ opt }}
      </button>
    </div>
  </div>
  <div v-else-if="block.kind === 'feedback.multi_select'" class="feedback multi-select">
    <p class="feedback-prompt">{{ block.payload.prompt || t("chat.ui.chooseMulti") }}</p>
    <div class="ms-options">
      <label
        v-for="opt in multiSelectOptions"
        :key="opt"
        class="ms-option"
        :class="{ checked: multiSelectChosen.includes(opt), disabled: multiSelectAtMax(opt) }"
      >
        <input
          v-model="multiSelectChosen"
          type="checkbox"
          :value="opt"
          :disabled="multiSelectAtMax(opt)"
        />
        <span>{{ opt }}</span>
      </label>
    </div>
    <div class="fb-footer">
      <button
        type="button"
        class="fb-btn fb-btn-primary ms-submit"
        :disabled="!multiSelectCanSubmit"
        @click="submitMultiSelect"
      >
        {{ block.payload.submit_label || t("chat.ui.submit") }}
      </button>
    </div>
  </div>
  <div
    v-else-if="block.kind === 'feedback.confirm'"
    class="feedback confirm"
    :class="{ danger: !!block.payload.danger }"
  >
    <p class="feedback-prompt">{{ block.payload.prompt }}</p>
    <div class="confirm-actions">
      <button
        type="button"
        class="fb-btn confirm-cancel"
        @click="emit('feedback', String(block.payload.cancel_label || t('common.cancel')))"
      >
        {{ block.payload.cancel_label || t("common.cancel") }}
      </button>
      <button
        type="button"
        class="fb-btn fb-btn-primary confirm-ok"
        @click="emit('feedback', String(block.payload.confirm_label || t('common.confirm')))"
      >
        {{ block.payload.confirm_label || t("common.confirm") }}
      </button>
    </div>
  </div>
  <div v-else-if="block.kind === 'feedback.text_input'" class="feedback text-input">
    <p class="feedback-prompt">{{ block.payload.prompt }}</p>
    <textarea
      v-if="!!block.payload.multiline"
      v-model="textValue"
      :placeholder="String(block.payload.placeholder || '')"
      :maxlength="maxLengthAttr"
      class="fb-control ti-control"
    />
    <input
      v-else
      v-model="textValue"
      type="text"
      :placeholder="String(block.payload.placeholder || '')"
      :maxlength="maxLengthAttr"
      class="fb-control ti-control"
    />
    <div class="fb-footer">
      <button
        type="button"
        class="fb-btn fb-btn-primary ti-submit"
        :disabled="!textValue.trim()"
        @click="submitTextInput"
      >
        {{ block.payload.submit_label || t("chat.ui.submit") }}
      </button>
    </div>
  </div>
  <div v-else-if="block.kind === 'feedback.date_input'" class="feedback date-input">
    <p class="feedback-prompt">{{ block.payload.prompt }}</p>
    <input
      v-model="dateValue"
      type="date"
      :min="strAttr(block.payload, 'min')"
      :max="strAttr(block.payload, 'max')"
      class="fb-control di-control"
    />
    <div class="fb-footer">
      <button
        type="button"
        class="fb-btn fb-btn-primary di-submit"
        :disabled="!dateValue"
        @click="submitDateInput"
      >
        {{ block.payload.submit_label || t("chat.ui.submit") }}
      </button>
    </div>
  </div>
  <div v-else-if="block.kind === 'feedback.date_range'" class="feedback date-range">
    <p class="feedback-prompt">{{ block.payload.prompt }}</p>
    <div class="dr-controls">
      <input
        v-model="dateStart"
        type="date"
        :min="strAttr(block.payload, 'min')"
        :max="strAttr(block.payload, 'max')"
        class="fb-control dr-control"
      />
      <span class="dr-sep">→</span>
      <input
        v-model="dateEnd"
        type="date"
        :min="strAttr(block.payload, 'min')"
        :max="strAttr(block.payload, 'max')"
        class="fb-control dr-control"
      />
    </div>
    <div class="fb-footer">
      <button
        type="button"
        class="fb-btn fb-btn-primary dr-submit"
        :disabled="!dateStart || !dateEnd || dateStart > dateEnd"
        @click="submitDateRange"
      >
        {{ block.payload.submit_label || t("chat.ui.submit") }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { t } from "@/i18n";
import type { UiBlock } from "@/types/message";

const props = defineProps<{
  block: UiBlock;
}>();

const emit = defineEmits<{
  feedback: [value: string];
}>();

const quickPick = computed(() => {
  const options = props.block.payload.options;
  return Array.isArray(options) ? (options as string[]) : [];
});

const multiSelectOptions = computed(() => {
  const options = props.block.payload.options;
  return Array.isArray(options) ? (options as string[]) : [];
});

const multiSelectChosen = ref<string[]>([]);
const multiSelectMax = computed(() => {
  const v = props.block.payload.max_select;
  return typeof v === "number" && v > 0 ? v : null;
});
const multiSelectMin = computed(() => {
  const v = props.block.payload.min_select;
  return typeof v === "number" && v > 0 ? v : 0;
});

function multiSelectAtMax(opt: string): boolean {
  const max = multiSelectMax.value;
  if (max === null) return false;
  return multiSelectChosen.value.length >= max && !multiSelectChosen.value.includes(opt);
}

const multiSelectCanSubmit = computed(
  () => multiSelectChosen.value.length >= multiSelectMin.value,
);

function submitMultiSelect() {
  if (!multiSelectCanSubmit.value) return;
  const value = multiSelectChosen.value.slice().sort().join(", ");
  emit("feedback", value);
  multiSelectChosen.value = [];
}

function strAttr(obj: Record<string, unknown>, key: string): string | undefined {
  const v = obj[key];
  return typeof v === "string" ? v : undefined;
}

const textValue = ref<string>(String(props.block.payload.default ?? ""));
const maxLengthAttr = computed(() => {
  const v = props.block.payload.max_length;
  return typeof v === "number" && v > 0 ? v : undefined;
});

function submitTextInput() {
  const value = textValue.value.trim();
  if (!value) return;
  emit("feedback", value);
  textValue.value = "";
}

const dateValue = ref<string>(String(props.block.payload.default ?? ""));
function submitDateInput() {
  if (!dateValue.value) return;
  emit("feedback", dateValue.value);
  dateValue.value = "";
}

const dateStart = ref<string>(String(props.block.payload.default_start ?? ""));
const dateEnd = ref<string>(String(props.block.payload.default_end ?? ""));
function submitDateRange() {
  if (!dateStart.value || !dateEnd.value || dateStart.value > dateEnd.value) return;
  emit("feedback", `${dateStart.value}, ${dateEnd.value}`);
  dateStart.value = "";
  dateEnd.value = "";
}

defineExpose({
  multiSelectChosen,
  submitMultiSelect,
  multiSelectAtMax,
  multiSelectCanSubmit,
  textValue,
  submitTextInput,
  dateValue,
  submitDateInput,
  dateStart,
  dateEnd,
  submitDateRange,
});
</script>

<style scoped>
.feedback-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.feedback button {
  margin-right: 0;
}
.feedback.multi-select .ms-options {
  display: grid;
  gap: 6px;
  margin-bottom: 14px;
}
.feedback.multi-select .ms-option {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 9px 11px;
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}
.feedback.multi-select .ms-option:hover:not(.disabled) {
  background: var(--surface-2);
  border-color: var(--line-2, #dfe1e6);
}
.feedback.multi-select .ms-option.checked {
  border-color: var(--line-2, #dfe1e6);
  background: var(--surface-2);
}
.feedback.multi-select .ms-option.disabled:not(.checked) {
  opacity: 0.4;
  cursor: not-allowed;
}
.feedback.multi-select .ms-option input {
  cursor: pointer;
  width: 15px;
  height: 15px;
  margin: 0;
  flex: none;
  accent-color: var(--ink, #0b0c0e);
  border-radius: 3px;
}
.feedback.multi-select .ms-option span {
  font-size: 13.5px;
  font-weight: 450;
  color: var(--ink-2, #3a3d44);
  line-height: 1.4;
}
.feedback.multi-select .ms-option.checked span {
  color: var(--ink, #0b0c0e);
  font-weight: 500;
}
.feedback.multi-select .ms-submit {
  margin-top: 0;
}
.feedback.text-input textarea.ti-control {
  min-height: 88px;
  resize: vertical;
  line-height: 1.55;
}
.feedback.text-input input.ti-control {
  min-height: 40px;
}
.feedback.date-range .dr-controls {
  display: flex;
  align-items: center;
  gap: 10px;
}
.feedback.date-range .dr-control {
  flex: 1;
  min-width: 0;
}
.feedback.date-range .dr-sep {
  flex: none;
  color: var(--muted-2, #64748b);
  font-size: 13px;
}
.feedback.confirm .confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 0;
}
.feedback.confirm .confirm-ok,
.feedback.confirm.danger .confirm-ok {
  background: var(--ink, #0b0c0e);
  color: var(--bg);
  border-color: var(--ink, #0b0c0e);
}
.feedback.confirm .confirm-cancel {
  background: var(--bg, #fff);
  color: var(--ink-2, #3a3d44);
  border: 1px solid var(--line-strong, #c9ccd3);
}
</style>
