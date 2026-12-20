<template>
  <div class="credential-fields atlas-controls">
    <div v-for="field in fields" :key="field.key" class="credential-field">
      <div class="credential-label-row">
        <label :for="inputId(field.key)">
          {{ field.label }}
          <span v-if="field.required" class="credential-required" aria-hidden="true">*</span>
        </label>
        <button
          v-if="saved && replacing.has(field.key)"
          type="button"
          class="btn sm ghost pill"
          :disabled="disabled"
          @click="cancelReplacement(field.key)"
        >{{ t("resources.pluginPacks.cancelReplacement") }}</button>
      </div>
      <div v-if="isSaved(field)" class="atlas-search credential-saved">
        <span class="credential-mask" :aria-label="t('common.saved')">*********</span>
        <button
          type="button"
          class="btn sm ghost pill"
          :disabled="disabled"
          :aria-label="t('resources.pluginPacks.replaceField', { field: field.label })"
          @click="replace(field.key)"
        >{{ t("resources.pluginPacks.replaceCredential") }}</button>
      </div>
      <input
        v-else
        :id="inputId(field.key)"
        :value="modelValue[field.key] || ''"
        class="atlas-search credential-input"
        :type="field.secret ? 'password' : 'text'"
        :required="field.required"
        :disabled="disabled"
        :placeholder="field.placeholder || ''"
        :autocomplete="field.secret ? 'new-password' : 'off'"
        :aria-describedby="fieldHint(field) ? `${inputId(field.key)}-hint` : undefined"
        autocapitalize="off"
        :spellcheck="false"
        @input="update(field.key, ($event.target as HTMLInputElement).value)"
      />
      <p v-if="fieldHint(field)" :id="`${inputId(field.key)}-hint`" class="credential-hint">
        {{ fieldHint(field) }}
      </p>
    </div>

    <div v-if="setupLinks.length || sharedHints.length" class="credential-guidance">
      <p v-for="hint in sharedHints" :key="hint" class="credential-hint">{{ hint }}</p>
      <div v-if="setupLinks.length" class="credential-links">
        <a
          v-for="link in setupLinks"
          :key="link.url"
          :href="link.url"
          target="_blank"
          rel="noopener noreferrer"
          class="credential-setup-link"
        >
          {{ setupLinks.length === 1 ? t("resources.pluginPacks.setupLink") : t("resources.pluginPacks.setupFieldLink", { field: link.label }) }}
          <span aria-hidden="true">↗</span>
        </a>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, reactive, watch } from "vue";
import type { PluginPackConfigField } from "@/composables/usePluginPacks";
import { t } from "@/i18n";

const props = withDefaults(defineProps<{
  fields: PluginPackConfigField[];
  modelValue: Record<string, string>;
  idPrefix: string;
  saved?: boolean;
  disabled?: boolean;
}>(), { saved: false, disabled: false });
const emit = defineEmits<{ "update:modelValue": [value: Record<string, string>] }>();
const replacing = reactive(new Set<string>());
const draft = reactive<Record<string, string>>({ ...props.modelValue });

watch(() => props.modelValue, (values) => {
  for (const key of Object.keys(draft)) if (!(key in values)) delete draft[key];
  Object.assign(draft, values);
});

watch(() => props.idPrefix, () => replacing.clear());

const setupLinks = computed(() => {
  const links = new Map<string, { url: string; label: string }>();
  for (const field of props.fields) {
    if (!field.setup_url || /\s/.test(field.setup_url)) continue;
    try {
      const url = new URL(field.setup_url);
      if (url.protocol !== "https:" || url.username || url.password) continue;
      if (!links.has(url.href)) links.set(url.href, { url: url.href, label: field.label });
    } catch { /* Invalid optional links are not displayed. */ }
  }
  return [...links.values()];
});

const hintCounts = computed(() => {
  const counts = new Map<string, number>();
  for (const field of props.fields) {
    const hint = field.hint?.trim();
    if (hint) counts.set(hint, (counts.get(hint) || 0) + 1);
  }
  return counts;
});
const sharedHints = computed(() => [...hintCounts.value].filter(([, count]) => count > 1).map(([hint]) => hint));

function fieldHint(field: PluginPackConfigField): string {
  const hint = field.hint?.trim() || "";
  return hintCounts.value.get(hint) === 1 ? hint : "";
}

function inputId(key: string): string { return `${props.idPrefix}-${key}`; }
function isSaved(field: PluginPackConfigField): boolean {
  return props.saved && field.required && !replacing.has(field.key);
}
function update(key: string, value: string): void {
  draft[key] = value;
  emit("update:modelValue", { ...draft });
}
async function replace(key: string): Promise<void> {
  replacing.add(key);
  await nextTick();
  document.getElementById(inputId(key))?.focus();
}
function cancelReplacement(key: string): void {
  replacing.delete(key);
  delete draft[key];
  emit("update:modelValue", { ...draft });
}
</script>

<style scoped>
.credential-fields { display: grid; gap: 20px; min-width: 0; }
.credential-guidance { display: grid; gap: 8px; padding-left: 4px; }
.credential-links { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.credential-setup-link {
  display: inline-flex; align-items: center; gap: 4px;
  color: var(--blue); font-size: 13px; font-weight: 550;
  line-height: 20px; text-decoration: none;
}
.credential-setup-link:hover { color: var(--blue-press); text-decoration: underline; text-underline-offset: 3px; }
.credential-setup-link:focus-visible { outline: 2px solid var(--blue-line); outline-offset: 3px; border-radius: 4px; }
.credential-field { display: grid; gap: 8px; min-width: 0; }
.credential-label-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 20px; }
.credential-label-row label { font-size: 13px; font-weight: 550; line-height: 20px; color: var(--ink); }
.credential-label-row .btn { height: 20px; padding: 0; }
.credential-required { margin-left: 3px; color: var(--err); }
.credential-input, .credential-saved { height: 40px; font: inherit; font-size: 14px; }
.credential-input { display: block; min-width: 0; outline: none; transition: border-color var(--dur-1) var(--ease); }
.credential-input:focus,
.credential-input:focus-visible { outline: none; box-shadow: none; }
.credential-input:disabled { opacity: 0.6; cursor: not-allowed; }
.credential-input:-webkit-autofill {
  -webkit-box-shadow: 0 0 0 1000px var(--bg) inset;
  -webkit-text-fill-color: var(--ink);
  caret-color: var(--ink);
}
.credential-saved { justify-content: space-between; padding-right: 8px; color: var(--muted); }
.credential-mask { letter-spacing: 0.14em; line-height: 1; transform: translateY(2px); }
.credential-hint { margin: 0; color: var(--muted); font-size: 12px; line-height: 20px; overflow-wrap: anywhere; }
</style>
