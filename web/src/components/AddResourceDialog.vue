<template>
  <BaseDialog
    :open="open"
    :title="dialogTitle"
    :description="dialogDescription"
    size="lg"
    @close="$emit('close')"
  >
    <!-- Step 1: choose kind -->
    <div v-if="step === 'kind'" class="kind-grid">
      <button
        v-for="form in creatableKinds"
        :key="form.kind"
        type="button"
        class="kind-card"
        @click="selectKind(form)"
      >
        <span class="kind-icon">{{ form.icon }}</span>
        <span class="kind-title">{{ form.label }}</span>
        <span class="kind-desc">{{ form.description }}</span>
      </button>
    </div>

    <!-- Step 2: choose acquisition method -->
    <div v-else-if="step === 'method'" class="method-list">
      <button
        v-for="m in methods"
        :key="m"
        type="button"
        class="method-card"
        @click="selectMethod(m)"
      >
        <strong>{{ methodMeta(m).title }}</strong>
        <span>{{ methodMeta(m).desc }}</span>
      </button>
    </div>

    <!-- Step 3: form -->
    <div v-else-if="step === 'form' && selectedKind" class="form-step">
      <!-- install (skill) -->
      <section v-if="method === 'install' && selectedKind.kind === 'skill'" class="install-box">
        <p class="atlas-hint">{{ t("resources.dialog.skillHint") }}</p>
        <label class="atlas-label">
          {{ t("resources.dialog.orPaste") }}
          <textarea v-model="installContent" class="atlas-textarea" rows="5" placeholder="---&#10;id: my-skill&#10;..." />
        </label>
        <div class="install-actions">
          <button
            type="button"
            class="atlas-btn atlas-btn-sm atlas-btn-ghost"
            :disabled="installing || !installContent"
            @click="doInstall({ content: installContent })"
          >
            {{ installing ? t("resources.dialog.installing") : t("resources.dialog.installContent") }}
          </button>
          <span v-if="installedSkill" class="install-ok">
            {{ t("resources.dialog.installed", { name: installedSkill.name }) }}
          </span>
          <span v-if="installError" class="config-error">{{ installError }}</span>
        </div>
      </section>

      <!-- identity -->
      <div class="identity">
        <label class="atlas-label">
          <span class="field-label">
            {{ t("resources.dialog.nameLabel") }} <span class="req">*</span>
          </span>
          <input
            v-model="name"
            class="atlas-input"
            :placeholder="t('resources.dialog.namePlaceholder')"
          />
        </label>
        <label class="atlas-label">
          <span class="field-label">
            {{ t("resources.dialog.slugLabel") }}
            <button type="button" class="link-btn" @click="slugManual = !slugManual">
              {{ slugManual ? t("resources.dialog.slugAuto") : t("resources.dialog.slugManual") }}
            </button>
          </span>
          <input
            v-if="slugManual"
            v-model="slug"
            class="atlas-input"
            :disabled="!!editing"
            placeholder="my-resource"
          />
          <code v-else class="slug-static">{{ slug || t("resources.dialog.slugPlaceholder") }}</code>
        </label>
      </div>

      <ResourceKindForm
        :form="selectedKind"
        :config="config"
        :credentials="credentials"
        :options="options"
        @update="onFieldUpdate"
        @browse="openPicker"
      />

      <label class="atlas-label toggle-label">
        <input v-model="enabled" type="checkbox" />
        <span class="toggle-text">{{ t("resources.dialog.enable") }}</span>
      </label>

      <p v-if="oauthHint" class="atlas-hint">{{ t("resources.dialog.oauthHint") }}</p>
      <p v-if="formError" class="config-error">{{ formError }}</p>
    </div>

    <template #footer>
      <button
        v-if="step !== 'kind' && !editing && !initialKind"
        type="button"
        class="atlas-btn atlas-btn-ghost"
        @click="goBack"
      >
        {{ t("resources.dialog.prev") }}
      </button>
      <button type="button" class="atlas-btn atlas-btn-ghost" @click="$emit('close')">
        {{ t("common.cancel") }}
      </button>
      <button
        v-if="step === 'form'"
        type="button"
        class="atlas-btn atlas-btn-primary"
        :disabled="submitting"
        @click="save"
      >
        {{ submitting ? t("common.saving") : t("common.save") }}
      </button>
    </template>
  </BaseDialog>

  <WorkspacePathPicker
    :open="pickerOpen"
    :project-id="projectId"
    :session-id="sessionId"
    @close="pickerOpen = false"
    @select="onPickPath"
  />
</template>

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import ResourceKindForm from "@/components/ResourceKindForm.vue";
import WorkspacePathPicker from "@/components/WorkspacePathPicker.vue";
import { t } from "@/i18n";
import {
  useResourceCatalog,
  type Acquisition,
  type FormField,
  type InstalledSkill,
  type KindForm,
  type ResourceBinding,
  type ResourceCreatePayload,
  type ResourceKind,
  type ResourceOptions,
  type ResourcePatchPayload,
} from "@/composables/useResourceCatalog";

const props = defineProps<{
  open: boolean;
  kinds: KindForm[];
  options: ResourceOptions;
  editing?: ResourceBinding | null;
  initialKind?: ResourceKind | null;
  currentUserId?: string | null;
  projectId?: string | null;
  sessionId?: string | null;
}>();

const emit = defineEmits<{
  close: [];
  submit: [payload: { mode: "create" | "edit"; id?: string; payload: ResourceCreatePayload | ResourcePatchPayload }];
  assist: [prompt: string];
}>();

const { installSkill, error: catalogError } = useResourceCatalog();

const BUILDER_BY_KIND: Partial<Record<string, string>> = {
  skill: "skill-creator",
};

type Method = Acquisition | "assist";

const step = ref<"kind" | "method" | "form">("kind");
const selectedKind = ref<KindForm | null>(null);
const method = ref<Method | null>(null);

const name = ref("");
const slug = ref("");
const slugManual = ref(false);
const enabled = ref(true);
const config = ref<Record<string, unknown>>({});
const credentials = ref<Record<string, string>>({});
const submitting = ref(false);
const formError = ref<string | null>(null);

const installContent = ref("");
const installing = ref(false);
const installedSkill = ref<InstalledSkill | null>(null);
const installError = ref<string | null>(null);

const pickerOpen = ref(false);
const pickerField = ref<string | null>(null);

const editing = computed(() => props.editing ?? null);
const creatableKinds = computed(() =>
  props.kinds.filter(
    (form) =>
      form.kind !== "team_profile" &&
      Array.isArray(form.acquisitions) &&
      form.acquisitions.length > 0,
  ),
);

const dialogTitle = computed(() => {
  if (editing.value) return t("resources.dialog.editTitle");
  if (step.value === "kind") return t("resources.dialog.kindTitle");
  const label = selectedKind.value?.label ?? t("resources.dialog.fallbackLabel");
  if (step.value === "method") return t("resources.dialog.methodTitle", { label });
  return t("resources.dialog.formTitle", { label });
});
const dialogDescription = computed(() => {
  if (step.value === "kind") return t("resources.dialog.kindDesc");
  if (step.value === "method") return t("resources.dialog.methodDesc");
  return selectedKind.value?.description ?? "";
});

const methods = computed<Method[]>(() => {
  const form = selectedKind.value;
  if (!form) return [];
  const list: Method[] = [...form.acquisitions];
  if (BUILDER_BY_KIND[form.kind]) list.push("assist");
  return list;
});

const oauthHint = computed(
  () => method.value === "oauth" || Boolean(config.value.authorize_url),
);

function slugify(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[-.]+|[-.]+$/g, "")
    .slice(0, 64);
}

watch(name, (value) => {
  if (!slugManual.value && !editing.value) slug.value = slugify(value);
});

function methodMeta(m: Method): { title: string; desc: string } {
  switch (m) {
    case "manual":
      return {
        title: t("resources.dialog.methodManualTitle"),
        desc: t("resources.dialog.methodManualDesc"),
      };
    case "install":
      return {
        title: t("resources.dialog.methodInstallTitle"),
        desc: t("resources.dialog.methodInstallDesc"),
      };
    case "oauth":
      return {
        title: t("resources.dialog.methodOauthTitle"),
        desc: t("resources.dialog.methodOauthDesc"),
      };
    case "assist":
      return {
        title: t("resources.dialog.methodAssistTitle"),
        desc: t("resources.dialog.methodAssistDesc"),
      };
    default:
      return { title: m, desc: "" };
  }
}

function resetBuffers() {
  name.value = "";
  slug.value = "";
  slugManual.value = false;
  enabled.value = true;
  config.value = {};
  credentials.value = {};
  formError.value = null;
  installContent.value = "";
  installedSkill.value = null;
  installError.value = null;
}

function selectKind(form: KindForm) {
  selectedKind.value = form;
  resetBuffers();
  const defaults: Record<string, unknown> = {};
  for (const field of form.fields) {
    if (!field.secret && field.default !== undefined && field.default !== null && field.default !== "") {
      defaults[field.name] = field.default;
    }
  }
  if (Object.keys(defaults).length) {
    config.value = defaults;
  }
  const ms = methods.value;
  if (ms.length <= 1) {
    selectMethod(ms[0] ?? "manual");
    return;
  }
  step.value = "method";
}

function selectMethod(m: Method) {
  if (m === "assist") {
    const builder = BUILDER_BY_KIND[selectedKind.value?.kind ?? ""];
    const label = selectedKind.value?.label ?? t("resources.dialog.fallbackLabel");
    emit("assist", t("resources.dialog.assistPrompt", { builder, label }));
    emit("close");
    return;
  }
  method.value = m;
  step.value = "form";
}

function goBack() {
  if (step.value === "form") {
    step.value = methods.value.length > 1 ? "method" : "kind";
    return;
  }
  if (step.value === "method") {
    step.value = "kind";
    selectedKind.value = null;
  }
}

function onFieldUpdate(payload: { name: string; secret: boolean; value: unknown }) {
  const target = payload.secret ? credentials : config;
  const next = { ...target.value } as Record<string, unknown>;
  if (payload.value === undefined || payload.value === "") {
    delete next[payload.name];
  } else {
    next[payload.name] = payload.value;
  }
  target.value = next as never;
}

function openPicker(fieldName: string) {
  pickerField.value = fieldName;
  pickerOpen.value = true;
}

function onPickPath(path: string) {
  if (pickerField.value) {
    config.value = { ...config.value, [pickerField.value]: path };
  }
  pickerOpen.value = false;
}

async function doInstall(payload: { url?: string; content?: string }) {
  installing.value = true;
  installError.value = null;
  try {
    // Default false: do not silently clobber an existing user skill.
    const skill = await installSkill({ ...payload, overwrite: false });
    if (!skill) {
      installError.value = catalogError.value || t("resources.dialog.installFailedSkill");
      return;
    }
    installedSkill.value = skill;
    config.value = { ...config.value, skill_id: skill.skill_id };
    if (!name.value) name.value = skill.name;
  } finally {
    installing.value = false;
  }
}

function requiredMissing(): FormField | null {
  const form = selectedKind.value;
  if (!form) return null;
  for (const field of form.fields) {
    if (!field.required || field.auto) continue;
    const value = field.secret ? credentials.value[field.name] : config.value[field.name];
    if (value === undefined || value === "" || (Array.isArray(value) && value.length === 0)) {
      return field;
    }
  }
  return null;
}

async function save() {
  if (!selectedKind.value) return;
  if (!name.value.trim()) {
    formError.value = t("resources.dialog.nameRequired");
    return;
  }
  const missing = requiredMissing();
  if (missing) {
    formError.value = t("resources.dialog.fieldRequired", { label: missing.label });
    return;
  }
  formError.value = null;
  submitting.value = true;
  try {
    const creds = { ...credentials.value };
    if (editing.value) {
      const patch: ResourcePatchPayload = {
        name: name.value.trim(),
        enabled: enabled.value,
        config: config.value,
      };
      if (Object.keys(creds).length) patch.credentials = creds;
      emit("submit", { mode: "edit", id: editing.value.id, payload: patch });
    } else {
      const payload: ResourceCreatePayload = {
        kind: selectedKind.value.kind,
        name: name.value.trim(),
        slug: (slug.value || slugify(name.value)).trim(),
        scope: { type: "user", user_id: props.currentUserId || "" },
        enabled: enabled.value,
        config: config.value,
      };
      if (Object.keys(creds).length) payload.credentials = creds;
      emit("submit", { mode: "create", payload });
    }
  } finally {
    submitting.value = false;
  }
}

function loadEditing(binding: ResourceBinding) {
  const form = props.kinds.find((k) => k.kind === binding.kind) ?? null;
  selectedKind.value = form;
  method.value = "manual";
  step.value = "form";
  name.value = binding.name;
  slug.value = binding.slug;
  slugManual.value = true;
  enabled.value = binding.enabled;
  config.value = { ...(binding.config ?? {}) };
  credentials.value = {};
  formError.value = null;
}

watch(
  () => [props.open, props.kinds.length] as const,
  ([open]) => {
    if (!open) return;
    if (props.editing) {
      loadEditing(props.editing);
    } else if (props.initialKind) {
      const form = props.kinds.find((k) => k.kind === props.initialKind) ?? null;
      if (form) {
        selectKind(form);
      }
    } else {
      step.value = "kind";
      selectedKind.value = null;
      method.value = null;
      resetBuffers();
    }
  },
  { immediate: true },
);
</script>

<style scoped>
.kind-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(9.5rem, 1fr));
  gap: 0.6rem;
}

.kind-card {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  padding: 0.85rem;
  text-align: left;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  background: var(--atlas-surface);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.kind-card:hover {
  border-color: var(--atlas-accent);
  background: var(--atlas-bg-muted);
}

.kind-icon {
  font-size: 1.4rem;
}

.kind-title {
  font-weight: 600;
  font-size: 0.9rem;
}

.kind-desc {
  font-size: 0.75rem;
  color: var(--atlas-fg-subtle);
  line-height: 1.35;
}

.method-list {
  display: grid;
  gap: 0.6rem;
}

.method-card {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  padding: 0.9rem 1rem;
  text-align: left;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  background: var(--atlas-surface);
  cursor: pointer;
}

.method-card:hover {
  border-color: var(--atlas-accent);
  background: var(--atlas-bg-muted);
}

.method-card span {
  font-size: 0.8rem;
  color: var(--atlas-fg-subtle);
}

.form-step {
  display: grid;
  gap: 0.9rem;
}

.identity {
  display: grid;
  grid-template-columns: 1fr 1fr;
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

.link-btn {
  border: none;
  background: transparent;
  color: var(--atlas-accent);
  cursor: pointer;
  font-size: 0.75rem;
  padding: 0;
}

.slug-static {
  display: inline-block;
  padding: 0.55rem 0.65rem;
  font-size: 0.8rem;
  color: var(--atlas-fg-subtle);
  font-family: var(--atlas-font-mono);
  background: var(--atlas-bg-muted);
  border-radius: var(--atlas-radius-md);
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

.install-box {
  display: grid;
  gap: 0.6rem;
  padding: 0.85rem;
  border: 1px dashed var(--atlas-border);
  border-radius: var(--atlas-radius-md);
}

.install-actions {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  flex-wrap: wrap;
}

.install-ok {
  font-size: 0.8rem;
  color: var(--atlas-success);
}

.path-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}

.path-row .atlas-input {
  flex: 1;
}

.config-error {
  color: var(--atlas-danger);
  font-size: 0.78rem;
}

@media (max-width: 520px) {
  .identity {
    grid-template-columns: 1fr;
  }
}
</style>
