<template>
  <div
    ref="rootEl"
    class="ui-block interactive feedback form"
    :class="{ dock: variant === 'dock' }"
  >
    <div v-if="formPrompt" class="form-prompt">
      <MarkdownMessage :content="formPrompt" :interactive="false" />
    </div>
    <div class="form-questions">
      <div v-for="(q, qi) in formQuestions" :key="qi" class="form-question">
        <p class="form-q-label">
          {{ q.label }}<span v-if="q.required" class="form-req">*</span>
        </p>
        <div v-if="q.type === 'single_select'" class="form-options single">
          <button
            v-for="opt in q.options"
            :key="opt"
            type="button"
            class="fb-btn fb-btn-option form-opt"
            :class="{ selected: formAnswers[qi] === opt }"
            @click="selectSingle(qi, opt)"
          >
            {{ opt }}
          </button>
          <button
            type="button"
            class="fb-btn fb-btn-option form-opt form-opt-other"
            :class="{ selected: formOtherActive[qi] }"
            @click="toggleOther(qi)"
          >
            {{ t("chat.ui.other") }}
          </button>
        </div>
        <div v-else-if="q.type === 'multi_select'" class="form-options multi">
          <label
            v-for="opt in q.options"
            :key="opt"
            class="ms-option"
            :class="{ checked: isMultiChosen(qi, opt) }"
          >
            <input
              type="checkbox"
              :checked="isMultiChosen(qi, opt)"
              @change="toggleMulti(qi, opt)"
            />
            <span>{{ opt }}</span>
          </label>
          <label class="ms-option ms-option-other" :class="{ checked: formOtherActive[qi] }">
            <input
              type="checkbox"
              :checked="formOtherActive[qi]"
              @change="toggleOther(qi)"
            />
            <span>{{ t("chat.ui.other") }}</span>
          </label>
        </div>
        <textarea
          v-else
          :value="formAnswers[qi]"
          rows="1"
          :placeholder="q.placeholder"
          class="fb-control form-text"
          @input="onFormTextInput(qi, $event)"
        />
        <textarea
          v-if="
            (q.type === 'single_select' || q.type === 'multi_select') &&
            formOtherActive[qi]
          "
          :value="formOtherText[qi]"
          rows="1"
          :placeholder="t('chat.ui.otherPlaceholder')"
          class="fb-control form-text form-other-text"
          @input="onFormOtherInput(qi, $event)"
        />
      </div>
    </div>
    <div class="fb-footer">
      <button type="button" class="fb-btn form-cancel" @click="cancelForm">
        {{ t("common.cancel") }}
      </button>
      <button
        type="button"
        class="fb-btn fb-btn-primary form-submit"
        :disabled="!formCanSubmit"
        @click="submitForm"
      >
        {{ block.payload.submit_label || t("chat.ui.submit") }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { t } from "@/i18n";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import type { UiBlock } from "@/types/message";

export interface FormQuestion {
  label: string;
  type: "single_select" | "multi_select" | "text";
  options: string[];
  placeholder: string;
  required: boolean;
  default?: unknown;
}

const props = withDefaults(
  defineProps<{
    block: UiBlock;
    variant?: "inline" | "dock";
  }>(),
  { variant: "inline" },
);

const emit = defineEmits<{
  feedback: [value: string];
}>();

const rootEl = ref<HTMLElement | null>(null);
const formPrompt = computed(() => String(props.block.payload.prompt ?? "").trim());

function defaultTokens(value: unknown): string[] {
  if (value == null || value === "") return [];
  if (Array.isArray(value)) {
    return value.map((item) => String(item).trim()).filter(Boolean);
  }
  return [String(value).trim()].filter(Boolean);
}

function initialFormState(questions: FormQuestion[]) {
  const answers: (string | string[])[] = [];
  const otherActive: boolean[] = [];
  const otherText: string[] = [];
  for (const q of questions) {
    const tokens = defaultTokens(q.default);
    if (q.type === "multi_select") {
      const chosen = tokens.filter((token) => q.options.includes(token));
      const extra = tokens.filter((token) => !q.options.includes(token));
      answers.push(chosen);
      otherActive.push(extra.length > 0);
      otherText.push(extra.join(", "));
    } else if (q.type === "single_select") {
      const first = tokens[0] ?? "";
      if (first && q.options.includes(first)) {
        answers.push(first);
        otherActive.push(false);
        otherText.push("");
      } else if (first) {
        answers.push("");
        otherActive.push(true);
        otherText.push(first);
      } else {
        answers.push("");
        otherActive.push(false);
        otherText.push("");
      }
    } else {
      answers.push(tokens.join(", "));
      otherActive.push(false);
      otherText.push("");
    }
  }
  return { answers, otherActive, otherText };
}

const formQuestions = computed<FormQuestion[]>(() => {
  const raw = props.block.payload.questions;
  if (!Array.isArray(raw)) return [];
  return raw.map((item) => {
    const q = item as {
      label?: string;
      type?: string;
      options?: unknown;
      placeholder?: string;
      required?: boolean;
      default?: unknown;
    };
    const options = Array.isArray(q.options) ? (q.options as string[]) : [];
    let type: FormQuestion["type"];
    if (q.type === "single_select" || q.type === "multi_select" || q.type === "text") {
      type = q.type;
    } else {
      type = options.length ? "single_select" : "text";
    }
    return {
      label: String(q.label ?? ""),
      type,
      options,
      placeholder: String(q.placeholder ?? ""),
      required: Boolean(q.required),
      default: q.default,
    };
  });
});

const _formInit = initialFormState(formQuestions.value);
const formAnswers = ref<(string | string[])[]>(_formInit.answers);
const formOtherActive = ref<boolean[]>(_formInit.otherActive);
const formOtherText = ref<string[]>(_formInit.otherText);

watch(
  () => JSON.stringify(props.block),
  (next, prev) => {
    if (next === prev) return;
    const state = initialFormState(formQuestions.value);
    formAnswers.value = state.answers;
    formOtherActive.value = state.otherActive;
    formOtherText.value = state.otherText;
    void nextTick(resizeAllFormTextareas);
  },
);

function selectSingle(qi: number, opt: string) {
  formAnswers.value[qi] = formAnswers.value[qi] === opt ? "" : opt;
  if (formAnswers.value[qi]) formOtherActive.value[qi] = false;
}

function toggleOther(qi: number) {
  const next = !formOtherActive.value[qi];
  formOtherActive.value[qi] = next;
  if (next) {
    if (formQuestions.value[qi]?.type === "single_select") formAnswers.value[qi] = "";
    void nextTick(resizeAllFormTextareas);
  } else {
    formOtherText.value[qi] = "";
  }
}

function setOtherText(qi: number, value: string) {
  formOtherText.value[qi] = value;
}

function isMultiChosen(qi: number, opt: string): boolean {
  const cur = formAnswers.value[qi];
  return Array.isArray(cur) && cur.includes(opt);
}

function toggleMulti(qi: number, opt: string) {
  const cur = formAnswers.value[qi];
  const arr = Array.isArray(cur) ? cur.slice() : [];
  const idx = arr.indexOf(opt);
  if (idx >= 0) arr.splice(idx, 1);
  else arr.push(opt);
  formAnswers.value[qi] = arr;
}

function setText(qi: number, value: string) {
  formAnswers.value[qi] = value;
}

const FORM_TEXT_MAX_ROWS = 6;

function resizeFormTextarea(el: HTMLTextAreaElement | null) {
  if (!el) return;
  const styles = getComputedStyle(el);
  const lh = Number.parseFloat(styles.lineHeight);
  const lineHeight = Number.isFinite(lh) && lh >= 8 ? lh : 20;
  const padY =
    Number.parseFloat(styles.paddingTop) + Number.parseFloat(styles.paddingBottom);
  const pad = Number.isFinite(padY) ? padY : 20;
  const minH = lineHeight + pad;
  const maxH = lineHeight * FORM_TEXT_MAX_ROWS + pad;
  el.style.height = "auto";
  const content = el.scrollHeight;
  el.style.height = `${Math.min(Math.max(content, minH), maxH)}px`;
  el.style.overflowY = content > maxH + 1 ? "auto" : "hidden";
}

function resizeAllFormTextareas() {
  rootEl.value
    ?.querySelectorAll<HTMLTextAreaElement>("textarea.form-text")
    .forEach((el) => resizeFormTextarea(el));
}

onMounted(() => {
  void nextTick(resizeAllFormTextareas);
});

watch(
  () => formOtherActive.value.join("\0"),
  () => void nextTick(resizeAllFormTextareas),
);

function onFormTextInput(qi: number, event: Event) {
  const el = event.target as HTMLTextAreaElement;
  setText(qi, el.value);
  resizeFormTextarea(el);
}

function onFormOtherInput(qi: number, event: Event) {
  const el = event.target as HTMLTextAreaElement;
  setOtherText(qi, el.value);
  resizeFormTextarea(el);
}

/** 答案里的换行压成空格，避免拆开 `label: value` 协议行。 */
function collapseFormLine(value: string): string {
  return value.replace(/[\r\n]+/g, " ").trim();
}

function formAnswerText(qi: number): string {
  const q = formQuestions.value[qi];
  const answer = formAnswers.value[qi];
  const other = formOtherActive.value[qi]
    ? collapseFormLine(formOtherText.value[qi] ?? "")
    : "";
  if (q?.type === "multi_select") {
    const base = Array.isArray(answer) ? answer.slice().sort() : [];
    if (other) base.push(other);
    return base.join(", ");
  }
  if (q?.type === "single_select") {
    if (formOtherActive.value[qi]) return other;
    return typeof answer === "string" ? collapseFormLine(answer) : "";
  }
  return typeof answer === "string" ? collapseFormLine(answer) : "";
}

const formCanSubmit = computed(() =>
  formQuestions.value.every((q, qi) => !q.required || formAnswerText(qi).length > 0),
);

function submitForm() {
  if (!formCanSubmit.value) return;
  const lines = formQuestions.value.map((q, qi) => {
    const text = formAnswerText(qi);
    return `${q.label}: ${text || t("chat.ui.skipped")}`;
  });
  emit("feedback", lines.join("\n"));
}

/** 固定取消：整表作废，不把未填题写成「跳过」。 */
function cancelForm() {
  emit("feedback", t("common.cancel"));
}

defineExpose({
  formQuestions,
  formAnswers,
  formOtherActive,
  formOtherText,
  selectSingle,
  isMultiChosen,
  toggleMulti,
  toggleOther,
  setText,
  setOtherText,
  formCanSubmit,
  submitForm,
});
</script>

<style scoped>
.ui-block.interactive {
  margin-top: 0.25rem;
  padding: 14px 16px 16px;
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 14px;
  background: var(--bg, #fff);
  box-shadow: var(--shadow-sm, 0 1px 2px rgba(24, 24, 27, 0.06));
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow: hidden;
}
.ui-block.interactive.dock {
  margin-top: 0;
  border-radius: 14px;
}
.fb-btn {
  border: 1px solid var(--line-strong, #c9ccd3);
  border-radius: 999px;
  padding: 7px 14px;
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  background: var(--bg, #fff);
  color: var(--ink, #0b0c0e);
  transition: background 0.15s ease, border-color 0.15s ease, transform 0.12s ease;
}
.fb-btn:hover:not(:disabled) {
  background: var(--surface-2);
  border-color: var(--ink-2, #3a3d44);
}
.fb-btn:active:not(:disabled) {
  transform: scale(0.98);
}
.fb-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.fb-btn:focus:not(:focus-visible) {
  outline: none;
  box-shadow: none;
}
.fb-btn:focus-visible {
  outline: 2px solid var(--ink-2, #3a3d44);
  outline-offset: 2px;
}
.fb-btn-primary {
  background: var(--ink, #0b0c0e);
  border-color: var(--ink, #0b0c0e);
  color: var(--bg);
}
.fb-btn-primary:hover:not(:disabled) {
  background: var(--ink-2, #3a3d44);
  border-color: var(--ink-2, #3a3d44);
}
.fb-btn-option {
  border-color: var(--line-strong, #c9ccd3);
  background: var(--bg, #fff);
  color: var(--ink, #0b0c0e);
}
.fb-btn-option:hover:not(:disabled) {
  background: var(--surface-2);
  border-color: var(--ink-2, #3a3d44);
}
.fb-footer {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
  gap: 8px;
}
.fb-footer .fb-btn-primary {
  min-width: 120px;
  padding: 8px 28px;
}
.fb-control {
  width: 100%;
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
  padding: 10px 12px;
  font: inherit;
  font-size: 13.5px;
  color: var(--ink, #0b0c0e);
  background: var(--bg, #fff);
  box-sizing: border-box;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.fb-control:hover {
  border-color: var(--line-2, #dfe1e6);
}
.fb-control:focus {
  outline: none;
  border-color: var(--ink-2, #3a3d44);
  background: var(--bg, #fff);
}
.fb-control:focus-visible {
  outline: 2px solid var(--ink-2, #3a3d44);
  outline-offset: 1px;
}
.feedback.form .form-prompt {
  margin: 0 0 12px;
}
.feedback.form .form-prompt :deep(.markdown-body > :first-child) {
  margin-top: 0;
}
.feedback.form .form-prompt :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}
.feedback.form textarea.form-text {
  display: block;
  min-height: 40px;
  max-height: calc(1.45em * 6 + 20px);
  line-height: 1.45;
  resize: none;
  overflow-x: hidden;
  overflow-y: hidden;
  overflow-wrap: anywhere;
  word-break: break-word;
  field-sizing: content;
}
.feedback.form .form-cancel {
  background: var(--bg, #fff);
  color: var(--ink-2, #3a3d44);
  border-color: var(--line-strong, #c9ccd3);
  padding: 8px 18px;
}
.feedback.form .form-cancel:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink, #0b0c0e);
  border-color: var(--ink-2, #3a3d44);
}
.feedback.form .form-questions {
  display: grid;
  gap: 16px;
}
.feedback.form .form-question {
  display: grid;
  gap: 8px;
}
.feedback.form .form-q-label {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink, #1a1c1f);
  line-height: 1.5;
}
.feedback.form .form-req {
  margin-left: 2px;
  color: var(--err, #dc2626);
}
.feedback.form .form-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.feedback.form .form-options.multi {
  display: grid;
  gap: 6px;
}
.feedback.form .form-opt.selected {
  background: var(--ink, #0b0c0e);
  border-color: var(--ink, #0b0c0e);
  color: var(--bg);
}
.feedback.form .form-opt.selected:hover:not(:disabled) {
  background: var(--ink-2, #3a3d44);
  border-color: var(--ink-2, #3a3d44);
  color: var(--bg);
}
.feedback.form .ms-option {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 9px 11px;
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.feedback.form .ms-option:hover {
  background: var(--surface-2);
  border-color: var(--line-2, #dfe1e6);
}
.feedback.form .ms-option.checked {
  border-color: var(--line-2, #dfe1e6);
  background: var(--surface-2);
}
.feedback.form .ms-option input {
  width: 15px;
  height: 15px;
  margin: 0;
  flex: none;
  accent-color: var(--ink, #0b0c0e);
  cursor: pointer;
}
.feedback.form .ms-option span {
  font-size: 13.5px;
  font-weight: 450;
  color: var(--ink-2, #3a3d44);
  line-height: 1.4;
}
.feedback.form .ms-option.checked span {
  color: var(--ink, #0b0c0e);
  font-weight: 500;
}
</style>
