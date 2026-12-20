<template>
  <div class="kind-form">
    <div v-for="field in visibleFields" :key="field.name" class="kind-field">
      <!-- boolean -->
      <label v-if="field.type === 'boolean'" class="atlas-label toggle-label">
        <input
          type="checkbox"
          :checked="boolValue(field)"
          @change="onBool(field, ($event.target as HTMLInputElement).checked)"
        />
        <span class="toggle-text">{{ field.label }}</span>
        <span v-if="field.hint" class="field-hint">{{ field.hint }}</span>
      </label>

      <!-- everything else -->
      <label v-else class="atlas-label">
        <span class="field-label">
          {{ field.label }}
          <span v-if="field.required" class="req">*</span>
          <span v-if="field.secret" class="secret-tag">{{ t("resources.form.secret") }}</span>
        </span>

        <!-- textarea -->
        <textarea
          v-if="field.type === 'textarea'"
          class="atlas-textarea"
          rows="4"
          :placeholder="field.placeholder"
          :value="textValue(field)"
          @input="onText(field, ($event.target as HTMLTextAreaElement).value)"
        />

        <!-- select -->
        <AtlasSelect
          v-else-if="field.type === 'select'"
          :model-value="textValue(field)"
          :options="[
            { value: '', label: t('resources.form.selectPlaceholder') },
            ...fieldOptions(field),
          ]"
          @update:model-value="(value) => onText(field, value)"
        />

        <!-- multiselect -->
        <div v-else-if="field.type === 'multiselect'" class="multiselect">
          <p v-if="!fieldOptions(field).length" class="field-hint">
            {{ t("resources.form.noOptions") }}
          </p>
          <label v-for="opt in fieldOptions(field)" :key="opt.value" class="ms-item">
            <input
              type="checkbox"
              :checked="listValue(field).includes(opt.value)"
              @change="onMulti(field, opt.value, ($event.target as HTMLInputElement).checked)"
            />
            <span>{{ opt.label }}</span>
          </label>
        </div>

        <!-- array -->
        <textarea
          v-else-if="field.type === 'array'"
          class="atlas-textarea"
          rows="3"
          :placeholder="field.placeholder || t('resources.form.linesPlaceholder')"
          :value="listValue(field).join('\n')"
          @input="onArray(field, ($event.target as HTMLTextAreaElement).value)"
        />

        <!-- keyvalue -->
        <textarea
          v-else-if="field.type === 'keyvalue'"
          class="atlas-textarea"
          rows="3"
          :placeholder="t('resources.form.headersPlaceholder')"
          :value="kvValue(field)"
          @input="onKeyValue(field, ($event.target as HTMLTextAreaElement).value)"
        />

        <!-- path (with browse) -->
        <span v-else-if="field.type === 'path'" class="path-row">
          <input
            class="atlas-input"
            type="text"
            :placeholder="field.placeholder"
            :value="textValue(field)"
            @input="onText(field, ($event.target as HTMLInputElement).value)"
          />
          <button
            type="button"
            class="atlas-btn atlas-btn-sm atlas-btn-ghost"
            @click="$emit('browse', field.name)"
          >
            {{ t("resources.form.browse") }}
          </button>
        </span>

        <!-- text / number -->
        <input
          v-else
          class="atlas-input"
          :type="field.type === 'number' ? 'number' : field.secret ? 'password' : 'text'"
          :placeholder="field.placeholder"
          :value="textValue(field)"
          @input="onText(field, ($event.target as HTMLInputElement).value)"
        />

        <span v-if="field.hint" class="field-hint">{{ field.hint }}</span>
      </label>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from "vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import { t } from "@/i18n";
import type {
  FormField,
  KindForm,
  ResourceOption,
  ResourceOptions,
} from "@/composables/useResourceCatalog";

const props = defineProps<{
  form: KindForm;
  config: Record<string, unknown>;
  credentials: Record<string, string>;
  options?: ResourceOptions;
}>();

const emit = defineEmits<{
  update: [payload: { name: string; secret: boolean; value: unknown }];
  browse: [name: string];
}>();

const visibleFields = computed(() => props.form.fields.filter((f) => !f.auto));

function raw(field: FormField): unknown {
  return field.secret ? props.credentials[field.name] : props.config[field.name];
}

function textValue(field: FormField): string {
  const value = raw(field);
  return value === undefined || value === null ? "" : String(value);
}

function boolValue(field: FormField): boolean {
  const value = raw(field);
  if (value === undefined || value === null) return Boolean(field.default);
  return Boolean(value);
}

function listValue(field: FormField): string[] {
  const value = raw(field);
  return Array.isArray(value) ? value.map((v) => String(v)) : [];
}

function kvValue(field: FormField): string {
  const value = raw(field);
  if (!value || typeof value !== "object" || Array.isArray(value)) return "";
  return Object.entries(value as Record<string, unknown>)
    .map(([k, v]) => `${k}: ${v}`)
    .join("\n");
}

function fieldOptions(field: FormField): ResourceOption[] {
  if (field.options_source) {
    return props.options?.[field.options_source] ?? [];
  }
  return (field.options ?? []).map((value) => ({ value, label: value }));
}

function push(field: FormField, value: unknown) {
  emit("update", { name: field.name, secret: Boolean(field.secret), value });
}

function onText(field: FormField, value: string) {
  if (field.type === "number") {
    push(field, value === "" ? undefined : Number(value));
    return;
  }
  push(field, value);
}

function onBool(field: FormField, checked: boolean) {
  push(field, checked);
}

function onMulti(field: FormField, value: string, checked: boolean) {
  const current = new Set(listValue(field));
  if (checked) current.add(value);
  else current.delete(value);
  push(field, [...current]);
}

function onArray(field: FormField, text: string) {
  const items = text
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
  push(field, items);
}

function onKeyValue(field: FormField, text: string) {
  const result: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const idx = line.indexOf(":");
    if (idx <= 0) continue;
    const key = line.slice(0, idx).trim();
    const value = line.slice(idx + 1).trim();
    if (key) result[key] = value;
  }
  push(field, result);
}
</script>

<style scoped>
.kind-form {
  display: grid;
  gap: 0.85rem;
}

.field-label {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}

.req {
  color: var(--atlas-danger);
}

.secret-tag {
  font-size: 0.66rem;
  font-weight: 600;
  padding: 0.05rem 0.35rem;
  border-radius: var(--atlas-radius-full);
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-muted);
}

.field-hint {
  font-size: 0.75rem;
  color: var(--atlas-fg-subtle);
  font-weight: 400;
}

.toggle-label {
  flex-direction: row;
  align-items: center;
  gap: 0.5rem;
}

.toggle-label input {
  width: auto;
  margin: 0;
}

.toggle-text {
  font-weight: 500;
}

.path-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}

.path-row .atlas-input {
  flex: 1;
}

.multiselect {
  display: grid;
  gap: 0.3rem;
  padding: 0.5rem;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  max-height: 12rem;
  overflow: auto;
}

.ms-item {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.85rem;
}

.ms-item input {
  width: auto;
  margin: 0;
}
</style>
