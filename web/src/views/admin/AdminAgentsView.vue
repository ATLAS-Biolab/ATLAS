<template>
  <div class="admin-agents">
    <header class="page-head">
      <div class="page-head-text">
        <h2 class="page-title">{{ t("admin.routes.agents") }}</h2>
      </div>
      <button type="button" class="create-btn" @click="openCreateForm">
        <AtlasIcon name="i-plus" size="sm" />
        <span>{{ t("admin.agents.create") }}</span>
      </button>
    </header>

    <p v-if="error" class="err">{{ error }}</p>

    <AtlasPillSwitch
      class="cat-switch"
      :label="t('admin.agents.categoryFilter')"
      :count="categoryTabs.length"
      :index="categoryTabs.findIndex((tab) => tab.value === listCategoryFilter)"
    >
      <button
        v-for="tab in categoryTabs"
        :key="tab.value"
        type="button"
        role="tab"
        :class="{ active: listCategoryFilter === tab.value }"
        :aria-selected="listCategoryFilter === tab.value"
        @click="listCategoryFilter = tab.value"
      >
        <span>{{ tab.label }}</span>
        <span class="cat-tab-count">{{ tab.count }}</span>
      </button>
    </AtlasPillSwitch>

    <p v-if="loading" class="muted state-msg">{{ t("common.loading") }}</p>
    <p v-else-if="!filteredAgents.length" class="muted state-msg">{{ t("admin.agents.empty") }}</p>

    <div v-else class="category-stack">
      <section
        v-for="group in agentGroups"
        :key="group.category"
        class="category-section"
      >
        <div class="section-head">
          <h3 class="section-title">{{ group.label }}</h3>
          <span class="section-meta">{{ t("admin.agents.countAgents", { n: group.agents.length }) }}</span>
        </div>
        <div class="agent-grid" :class="{ 'is-main': group.category === 'main' }">
          <article
            v-for="agent in group.agents"
            :key="agent.agent_id"
            class="agent-card"
            :class="{ featured: agent.is_main }"
            role="button"
            tabindex="0"
            @click="startEdit(agent)"
            @keydown.enter.prevent="startEdit(agent)"
            @keydown.space.prevent="startEdit(agent)"
          >
            <div class="ac-top">
              <div class="ac-ic">
                <AtlasIcon name="i-bot" size="lg" />
              </div>
              <div class="ac-grow">
                <div class="ac-title-row">
                  <h4 class="ac-name" :title="agent.name">{{ agent.name }}</h4>
                  <span class="ac-status" :data-active="agent.is_active ? '1' : '0'">
                    {{ agent.is_active ? t("admin.agents.active") : t("common.disable") }}
                  </span>
                </div>
                <p class="ac-desc" :title="agent.description || ''">
                  {{ agent.description || t("agents.noDescription") }}
                </p>
              </div>
              <div class="ac-menu-wrap" @click.stop>
                <button
                  type="button"
                  class="ac-menu-btn"
                  :class="{ active: openMenuId === agent.agent_id }"
                  :aria-label="t('common.edit')"
                  @click="toggleMenu(agent.agent_id)"
                >
                  <AtlasIcon name="i-dots" size="sm" />
                </button>
                <div
                  v-if="openMenuId === agent.agent_id"
                  class="ac-dropdown"
                  @click.stop
                >
                  <button type="button" class="ac-dropdown-item" @click="onMenuEdit(agent)">
                    <AtlasIcon name="i-pencil" size="sm" />
                    {{ t("common.edit") }}
                  </button>
                  <button
                    v-if="!agent.is_main"
                    type="button"
                    class="ac-dropdown-item"
                    :class="agent.is_active ? 'danger' : 'success'"
                    @click="onMenuToggleActive(agent)"
                  >
                    <AtlasIcon :name="agent.is_active ? 'i-power' : 'i-check'" size="sm" />
                    {{ agent.is_active ? t("common.disable") : t("common.enable") }}
                  </button>
                </div>
              </div>
            </div>
            <div class="ac-foot">
              <span v-if="agent.is_main" class="ac-meta">{{ t("admin.agents.mainSession") }}</span>
              <span v-else class="ac-meta">
                {{
                  agent.tools.includes("*")
                    ? t("admin.agents.inheritToolsBadge")
                    : t("admin.agents.countTools", { n: agent.tools.length })
                }}
              </span>
            </div>
          </article>
        </div>
      </section>
    </div>

    <BaseDialog
      :open="showForm"
      :title="formTitle"
      :description="formDescription_"
      size="lg"
      @close="cancelForm"
    >
      <div class="dialog-form">
        <p v-if="error" class="err">{{ error }}</p>
        <label class="field">
          <span>{{ t("agents.colName") }}</span>
          <input
            v-model="formName"
            class="atlas-input"
            maxlength="100"
            :placeholder="t('admin.agents.namePlaceholder')"
          />
        </label>
        <label v-if="!editingId && formScope === 'public'" class="field">
          <span>{{ t("admin.agents.agentIdLabel") }}</span>
          <input
            v-model="formAgentId"
            class="atlas-input"
            maxlength="100"
            :placeholder="t('admin.agents.agentIdPlaceholder')"
          />
        </label>
        <div v-if="editingId" class="readonly-row">
          <div class="readonly-item">
            <span class="muted">ID</span>
            <code>{{ formAgentId }}</code>
          </div>
          <div class="readonly-item">
            <span class="muted">Scope</span>
            <span>{{ formScope }}</span>
          </div>
          <div class="readonly-item">
            <span class="muted">Category</span>
            <span>{{ categoryLabel(formCategory) }}</span>
          </div>
        </div>
        <div v-else class="inline-fields">
          <label class="field">
            <span>Scope</span>
            <AtlasSelect
              v-model="formScope"
              :options="scopeOptions"
              @update:model-value="onScopeChange"
            />
          </label>
          <label class="field">
            <span>{{ t("admin.agents.roleKindLabel") }}</span>
            <AtlasSelect v-model="formRoleKind" :options="roleKindOptions" />
          </label>
        </div>
        <label v-if="editingId && !editingMain" class="field">
          <span>{{ t("admin.agents.roleKindLabel") }}</span>
          <AtlasSelect v-model="formRoleKind" :options="roleKindOptions" />
        </label>
        <label class="field">
          <span>{{ t("admin.agents.memoryAccessLabel") }}</span>
          <AtlasSelect v-model="formMemoryAccess" :options="memoryAccessOptions" />
        </label>
        <p class="field-hint">{{ t("admin.agents.memoryAccessHint") }}</p>

        <template v-if="!editingMain">
          <div class="thinking-switch-row">
            <span>{{ t("admin.agents.inheritToolsLabel") }}</span>
            <AtlasSwitch v-model="formInheritTools" />
          </div>
          <p class="field-hint">{{ t("admin.agents.inheritToolsHint") }}</p>
          <label class="field">
            <span>{{ t("admin.agents.approvalPolicyLabel") }}</span>
            <AtlasSelect v-model="formApprovalPolicy" :options="approvalPolicyOptions" />
          </label>
          <label class="field">
            <span>{{ t("admin.monitoring.colModel") }}</span>
            <AtlasSelect
              :model-value="formModel"
              :options="formModelSelectOptions"
              @update:model-value="onFormModelChange"
            />
            <p class="field-hint">{{ t("admin.agents.modelHint") }}</p>
          </label>
          <div v-if="showThinkingControls" class="thinking-panel">
            <div class="thinking-switch-row">
              <span>{{ t("chat.model.thinkingMode") }}</span>
              <AtlasSwitch v-model="formThinkingEnabled" />
            </div>
            <p class="field-hint">{{ t("admin.agents.thinkingHint") }}</p>
            <label v-if="formEffortOptions.length" class="field field--nested">
              <span>{{ t("chat.model.effort") }}</span>
              <AtlasSelect
                v-model="formThinkingEffort"
                :options="formEffortOptions"
                :disabled="!formThinkingEnabled"
              />
            </label>
          </div>
        </template>
        <label class="field">
          <span>{{ t("admin.agents.descriptionLabel") }}</span>
          <input
            v-model="formDescription"
            class="atlas-input"
            maxlength="500"
            :placeholder="t('admin.agents.descriptionPlaceholder')"
          />
        </label>
        <div v-if="editingMain" class="field">
          <span>{{ t("admin.agents.resolvedPromptLabel") }}</span>
          <p class="field-hint">{{ t("admin.agents.resolvedPromptHint") }}</p>
          <pre class="prompt-preview">{{ formResolvedPrompt || t("admin.agents.promptEmpty") }}</pre>
        </div>
        <label v-else class="field">
          <span>{{ t("admin.agents.instructionsLabel") }}</span>
          <textarea
            v-model="formInstructions"
            class="atlas-input form-textarea"
            rows="10"
            :placeholder="t('admin.agents.instructionsPlaceholder')"
          />
        </label>
        <div v-if="editingMain" class="field">
          <span>{{ t("admin.agents.systemToolsLabel") }}</span>
          <p class="field-hint">{{ t("admin.agents.systemToolsHint") }}</p>
          <div class="selected-tools frozen-tools">
            <span v-for="t in frozenBuiltinTools" :key="t" class="tool-tag tool-tag-frozen">
              {{ t }}
            </span>
          </div>
        </div>
        <div v-if="!editingMain && formInheritTools" class="field">
          <span>{{ t("agents.colTools") }}</span>
          <p class="field-hint">{{ t("admin.agents.inheritToolsNotice") }}</p>
        </div>
        <label v-else class="field">
          <span>{{ editingMain ? t("admin.agents.extraToolsLabel") : t("agents.colTools") }}</span>
          <p v-if="editingMain" class="field-hint">{{ t("admin.agents.extraToolsHint") }}</p>
          <div class="tool-selector">
            <AtlasSearch
              v-model="toolSearch"
              :placeholder="t('admin.agents.searchTools')"
            />
            <div v-if="selectedTools.length" class="selected-tools">
              <span v-for="t in selectedTools" :key="t" class="tool-tag">
                {{ t }}
                <button type="button" class="tool-tag-remove" @click="removeTool(t)">&times;</button>
              </span>
            </div>
            <div v-if="filteredOptions.length" class="tool-dropdown">
              <div
                v-for="opt in filteredOptions"
                :key="opt.value"
                class="tool-option"
                :class="{
                  'tool-option-pack': opt.source === 'pack',
                }"
                @click="toggleTool(opt.value)"
              >
                <span class="tool-option-label">{{ opt.label }}</span>
                <span class="tool-option-desc">{{ opt.description }}</span>
              </div>
            </div>
          </div>
        </label>
        <template v-if="!editingMain">
          <div class="inline-fields">
            <label class="field">
              <span>{{ t("admin.agents.skillModeLabel") }}</span>
              <AtlasSelect v-model="formSkillMode" :options="skillModeOptions" />
            </label>
            <label class="field">
              <span>{{ t("admin.agents.mcpModeLabel") }}</span>
              <AtlasSelect v-model="formMcpMode" :options="mcpModeOptions" />
            </label>
          </div>
          <div v-if="formSkillMode === 'explicit'" class="thinking-switch-row">
            <span>{{ t("admin.agents.skillPreloadLabel") }}</span>
            <AtlasSwitch v-model="formSkillPreload" />
          </div>
        </template>
        <label v-if="editingMain || formSkillMode === 'explicit'" class="field">
          <span>{{ t("admin.agents.skillsLabel") }}</span>
          <p class="field-hint">{{ t("admin.agents.skillsHint") }}</p>
          <div class="tool-selector">
            <AtlasSearch
              v-model="skillSearch"
              :placeholder="t('admin.agents.searchSkills')"
            />
            <div v-if="selectedSkills.length" class="selected-tools">
              <span v-for="s in selectedSkills" :key="s" class="tool-tag" :title="s">
                {{ skillOptionLabel(s) }}
                <span v-if="skillOptionLayer(s) === 'agent'" class="skill-layer-pill">
                  {{ t("admin.agents.agentSkillBadge") }}
                </span>
                <button type="button" class="tool-tag-remove" @click="removeSkill(s)">&times;</button>
              </span>
            </div>
            <div v-if="filteredSkillOptions.length" class="tool-dropdown">
              <div
                v-for="opt in filteredSkillOptions"
                :key="opt.value"
                class="tool-option"
                @click="toggleSkill(opt.value)"
              >
                <span class="tool-option-label">
                  {{ opt.label }}
                  <span v-if="opt.layer === 'agent'" class="skill-layer-pill">
                    {{ t("admin.agents.agentSkillBadge") }}
                  </span>
                </span>
                <span class="tool-option-desc">{{ opt.description }}</span>
              </div>
            </div>
          </div>
        </label>
        <label v-if="!editingMain && formMcpMode === 'explicit'" class="field">
          <span>{{ t("admin.agents.mcpServersLabel") }}</span>
          <div class="tool-selector">
            <input
              v-model="mcpSearch"
              class="atlas-input"
              :placeholder="t('admin.agents.mcpSearchPlaceholder')"
            />
            <div v-if="selectedMcpSlugs.length" class="selected-tools">
              <span v-for="slug in selectedMcpSlugs" :key="slug" class="tool-tag">
                {{ slug }}
                <button type="button" class="tool-tag-remove" @click="removeMcp(slug)">&times;</button>
              </span>
            </div>
            <div v-if="filteredMcpOptions.length" class="tool-dropdown">
              <div
                v-for="opt in filteredMcpOptions"
                :key="opt.value"
                class="tool-option"
                @click="toggleMcp(opt.value)"
              >
                <span class="tool-option-label">{{ opt.label }}</span>
                <span class="tool-option-desc">{{ opt.description || opt.value }}</span>
              </div>
            </div>
          </div>
        </label>
      </div>
      <template #footer>
        <button type="button" class="atlas-btn" @click="cancelForm">{{ t("common.cancel") }}</button>
        <button
          type="button"
          class="atlas-btn atlas-btn-primary"
          :disabled="
            !formName.trim() ||
            (!editingMain && !formInstructions.trim()) ||
            submitting
          "
          @click="handleSubmit"
        >
          {{ submitting ? t("common.processing") : editingId ? t("common.save") : t("common.create") }}
        </button>
      </template>
    </BaseDialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { t, tEnum } from "@/i18n";
import { compareText } from "@/lib/formatNumber";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import AtlasSwitch from "@/components/common/AtlasSwitch.vue";
import {
  useAgents,
  type AgentCategory,
  type AgentConfig,
  type AgentRoleKind,
  type ApprovalPolicy,
  type MemoryAccess,
} from "@/composables/useAgents";
import { apiFetch } from "@/api/client";
import type { LlmModelItem } from "@/stores/llm";

const openMenuId = ref<string | null>(null);

const {
  agents,
  toolOptions,
  toolGroupOptions,
  builtinToolNames,
  skillOptions,
  mcpServerOptions,
  loading,
  error,
  fetchAgents,
  fetchCapabilityOptions,
  createAgent,
  updateAgent,
} = useAgents();

const showForm = ref(false);
const editingId = ref<string | null>(null);
const submitting = ref(false);
const formName = ref("");
const formAgentId = ref("");
const formScope = ref<"public" | "user">("public");
const formCategory = ref<AgentCategory>("worker");
const formRoleKind = ref<AgentRoleKind>("specialist");
const formInheritTools = ref(false);
const formApprovalPolicy = ref<ApprovalPolicy>("bubble");
const formMemoryAccess = ref<"" | MemoryAccess>("");
const initialMemoryAccess = ref<"" | MemoryAccess>("");
const formSkillMode = ref<"none" | "explicit">("none");
const formSkillPreload = ref(false);
const formMcpMode = ref<"none" | "explicit" | "inherit">("none");
const selectedMcpSlugs = ref<string[]>([]);
const mcpSearch = ref("");
const formDescription = ref("");
const formInstructions = ref("");
const formModel = ref("");
const formThinkingEnabled = ref(false);
const formThinkingEffort = ref("");
const modelOptions = ref<LlmModelItem[]>([]);
const approvalPolicyOptions = computed(() => [
  { value: "bubble", label: t("admin.agents.approvalBubble") },
  { value: "auto_deny", label: t("admin.agents.approvalAutoDeny") },
]);
const memoryAccessOptions = computed(() => [
  { value: "", label: t("admin.agents.memoryAccessDefault") },
  { value: "none", label: t("admin.agents.memoryAccessNone") },
  { value: "read_only", label: t("admin.agents.memoryAccessReadOnly") },
  { value: "read_write", label: t("admin.agents.memoryAccessReadWrite") },
]);
const skillModeOptions = computed(() => [
  { value: "none", label: t("admin.agents.skillModeNone") },
  { value: "explicit", label: t("admin.agents.skillModeExplicit") },
]);
const mcpModeOptions = computed(() => [
  { value: "none", label: t("admin.agents.mcpModeNone") },
  { value: "explicit", label: t("admin.agents.mcpModeExplicit") },
  { value: "inherit", label: t("admin.agents.mcpModeInherit") },
]);
const scopeOptions = computed(() => [
  { value: "public", label: t("admin.agents.scopePublic") },
  { value: "user", label: t("admin.agents.scopeUser") },
]);
const roleKindOptions = computed(() => [
  { value: "specialist", label: t("admin.agents.roleSpecialist") },
  { value: "generic", label: t("admin.agents.roleGeneric") },
]);

function categoryForRoleKind(roleKind: AgentRoleKind): AgentCategory {
  if (roleKind === "primary") return "main";
  if (roleKind === "team_member") return "team_member";
  if (roleKind === "internal") return "team_orchestration";
  return "worker";
}

function roleKindForAgent(agent: AgentConfig): AgentRoleKind {
  if (agent.role_kind) return agent.role_kind;
  if (agent.is_main || agent.category === "main") return "primary";
  if (agent.category === "team_member") return "team_member";
  if (agent.category === "team_orchestration") return "internal";
  return "specialist";
}

watch(formRoleKind, (rk) => {
  formCategory.value = categoryForRoleKind(rk);
});
const formModelSelectOptions = computed(() => [
  { value: "", label: t("admin.agents.autoRoute") },
  ...modelOptions.value.map((m) => ({ value: m.id, label: m.display_name || m.id })),
]);
const selectedFormModel = computed(
  () => modelOptions.value.find((item) => item.id === formModel.value) || null,
);
const showThinkingControls = computed(
  () => Boolean(formModel.value) && Boolean(selectedFormModel.value?.thinking_supported),
);
const formEffortOptions = computed(() =>
  (selectedFormModel.value?.thinking_efforts || []).map((effort) => ({
    value: effort,
    label: tEnum("chat.model.effortLevels", effort),
  })),
);

function defaultEffort(model: LlmModelItem): string {
  return model.thinking_default_effort || model.thinking_efforts?.[0] || "";
}

function applyThinkingDefaults(modelId: string) {
  const model = modelOptions.value.find((item) => item.id === modelId);
  if (!modelId || !model?.thinking_supported) {
    formThinkingEnabled.value = false;
    formThinkingEffort.value = "";
    return;
  }
  formThinkingEnabled.value = model.thinking_default_enabled !== false;
  formThinkingEffort.value = defaultEffort(model);
}

function onFormModelChange(modelId: string) {
  formModel.value = modelId;
  applyThinkingDefaults(modelId);
}

function llmPayload() {
  if (!formModel.value) {
    return { model: "", thinking_enabled: null, thinking_effort: "" };
  }
  return {
    model: formModel.value,
    thinking_enabled: formThinkingEnabled.value,
    thinking_effort: formThinkingEffort.value || null,
  };
}

function applyStoredThinking(agent: {
  model: string | null;
  thinking_enabled: boolean | null;
  thinking_effort: string | null;
}) {
  formModel.value = agent.model || "";
  const model = modelOptions.value.find((item) => item.id === formModel.value);
  if (formModel.value && model?.thinking_supported) {
    formThinkingEnabled.value =
      typeof agent.thinking_enabled === "boolean"
        ? agent.thinking_enabled
        : model.thinking_default_enabled !== false;
    formThinkingEffort.value = agent.thinking_effort || defaultEffort(model);
    return;
  }
  formThinkingEnabled.value = false;
  formThinkingEffort.value = "";
}

watch(modelOptions, () => {
  if (!showForm.value || !editingId.value) return;
  const agent = agents.value.find((item) => item.agent_id === editingId.value);
  if (agent) applyStoredThinking(agent);
});

async function loadModelOptions() {
  try {
    const res = await apiFetch("/api/auth/llm-models");
    if (res.ok) {
      const data = await res.json();
      modelOptions.value = data.items || [];
    }
  } catch {
    // 模型列表加载失败不阻塞表单
  }
}
const formResolvedPrompt = ref("");
const selectedTools = ref<string[]>([]);
const selectedSkills = ref<string[]>([]);
const toolSearch = ref("");
const skillSearch = ref("");
const listCategoryFilter = ref<"all" | AgentCategory>("all");

type CategoryKey = AgentCategory;

const CATEGORY_ORDER: CategoryKey[] = ["main", "worker"];

const CATEGORY_SHORT: Record<CategoryKey, string> = {
  main: "Main",
  worker: "Worker",
  team_member: "Team Member",
  team_orchestration: "Orchestration",
};

function categoryMetaLabel(key: CategoryKey): string {
  return t(`admin.agents.categoryLabels.${key}`);
}

const editingMain = computed(() => Boolean(editingId.value) && formCategory.value === "main");

const formTitle = computed(() => {
  if (editingMain.value) return t("admin.agents.dialogEditMain");
  return editingId.value ? t("admin.agents.dialogEdit") : t("admin.agents.dialogCreate");
});

const formDescription_ = computed(() => {
  if (editingMain.value) return t("admin.agents.dialogEditMainDesc");
  return editingId.value ? t("admin.agents.dialogEditDesc") : t("admin.agents.dialogCreateDesc");
});

const frozenBuiltinTools = computed(() => {
  const names = builtinToolNames.value.length
    ? builtinToolNames.value
    : toolOptions.value.filter((o) => o.source === "builtin").map((o) => o.value);
  return [...names].sort(compareText);
});

const filteredAgents = computed(() => {
  if (listCategoryFilter.value === "all") return agents.value;
  return agents.value.filter((a) => a.category === listCategoryFilter.value);
});

const categoryTabs = computed(() => {
  const mainCount = agents.value.filter((a) => a.category === "main").length;
  const workerCount = agents.value.filter((a) => a.category === "worker").length;
  return [
    { value: "all" as const, label: t("common.all"), count: mainCount + workerCount },
    { value: "main" as const, label: CATEGORY_SHORT.main, count: mainCount },
    { value: "worker" as const, label: CATEGORY_SHORT.worker, count: workerCount },
  ];
});

const agentGroups = computed(() => {
  const source = filteredAgents.value;
  const cats =
    listCategoryFilter.value === "all"
      ? CATEGORY_ORDER
      : ([listCategoryFilter.value] as CategoryKey[]);
  return cats
    .map((category) => ({
      category,
      label: categoryMetaLabel(category),
      agents: source.filter((a) => a.category === category),
    }))
    .filter((g) => g.agents.length > 0);
});

function categoryLabel(category: CategoryKey): string {
  return CATEGORY_SHORT[category] ?? category;
}

const filteredOptions = computed(() => {
  const q = toolSearch.value.toLowerCase().trim();
  const groupOpts = editingMain.value
    ? []
    : toolGroupOptions.value.map((g) => ({
        value: g.value,
        label: g.label,
        description: g.description,
        source: "group" as const,
      }));
  let opts = [...groupOpts, ...toolOptions.value].filter(
    (o) => !selectedTools.value.includes(o.value),
  );
  if (editingMain.value) {
    opts = opts.filter((o) => o.source === "pack");
  }
  opts = [...opts].sort((a, b) => {
    if (a.source !== b.source) {
      const order = { group: 0, builtin: 1, pack: 2 } as const;
      return order[a.source] - order[b.source];
    }
    return compareText(a.label, b.label);
  });
  if (!q) return opts;
  return opts.filter(
    (o) =>
      o.label.toLowerCase().includes(q) ||
      o.value.toLowerCase().includes(q) ||
      o.description.toLowerCase().includes(q),
  );
});

const filteredMcpOptions = computed(() => {
  const q = mcpSearch.value.toLowerCase().trim();
  const opts = mcpServerOptions.value.filter((o) => !selectedMcpSlugs.value.includes(o.value));
  if (!q) return opts;
  return opts.filter(
    (o) =>
      o.label.toLowerCase().includes(q) ||
      o.value.toLowerCase().includes(q) ||
      (o.description || "").toLowerCase().includes(q),
  );
});

function toggleMcp(value: string) {
  const idx = selectedMcpSlugs.value.indexOf(value);
  if (idx >= 0) selectedMcpSlugs.value.splice(idx, 1);
  else selectedMcpSlugs.value.push(value);
  mcpSearch.value = "";
}

function removeMcp(value: string) {
  selectedMcpSlugs.value = selectedMcpSlugs.value.filter((s) => s !== value);
}

const skillOptionMap = computed(() => {
  const map = new Map<string, { label: string; layer?: string }>();
  for (const opt of skillOptions.value) {
    map.set(opt.value, { label: opt.label, layer: opt.layer });
  }
  return map;
});

function skillOptionLabel(skillId: string): string {
  return skillOptionMap.value.get(skillId)?.label || skillId;
}

function skillOptionLayer(skillId: string): string | undefined {
  return skillOptionMap.value.get(skillId)?.layer;
}

const filteredSkillOptions = computed(() => {
  const q = skillSearch.value.toLowerCase().trim();
  const opts = skillOptions.value.filter(
    (o) =>
      !selectedSkills.value.includes(o.value) &&
      !((editingMain.value || formScope.value !== "public") && o.layer === "agent"),
  );
  if (!q) return opts;
  return opts.filter(
    (o) =>
      o.label.toLowerCase().includes(q) ||
      o.value.toLowerCase().includes(q) ||
      (o.description || "").toLowerCase().includes(q),
  );
});

function toggleTool(value: string) {
  const idx = selectedTools.value.indexOf(value);
  if (idx >= 0) selectedTools.value.splice(idx, 1);
  else selectedTools.value.push(value);
  toolSearch.value = "";
}

function removeTool(value: string) {
  selectedTools.value = selectedTools.value.filter((t) => t !== value);
}

function toggleSkill(value: string) {
  const idx = selectedSkills.value.indexOf(value);
  if (idx >= 0) selectedSkills.value.splice(idx, 1);
  else selectedSkills.value.push(value);
  skillSearch.value = "";
}

function removeSkill(value: string) {
  selectedSkills.value = selectedSkills.value.filter((s) => s !== value);
}

function openCreateForm() {
  error.value = null;
  editingId.value = null;
  formName.value = "";
  formAgentId.value = "";
  formScope.value = "public";
  formRoleKind.value = "specialist";
  formCategory.value = "worker";
  formInheritTools.value = false;
  formApprovalPolicy.value = "bubble";
  formMemoryAccess.value = "";
  initialMemoryAccess.value = "";
  formSkillMode.value = "none";
  formSkillPreload.value = false;
  formMcpMode.value = "none";
  selectedMcpSlugs.value = [];
  mcpSearch.value = "";
  formDescription.value = "";
  formInstructions.value = "";
  formModel.value = "";
  formThinkingEnabled.value = false;
  formThinkingEffort.value = "";
  formResolvedPrompt.value = "";
  selectedTools.value = [];
  selectedSkills.value = [];
  toolSearch.value = "";
  skillSearch.value = "";
  showForm.value = true;
}

function onScopeChange() {
  if (
    formScope.value === "user" &&
    formRoleKind.value !== "specialist" &&
    formRoleKind.value !== "generic"
  ) {
    formRoleKind.value = "specialist";
  }
}

function startEdit(agent: AgentConfig) {
  error.value = null;
  editingId.value = agent.agent_id;
  formName.value = agent.name;
  formAgentId.value = agent.agent_id;
  formScope.value = agent.scope;
  formRoleKind.value = roleKindForAgent(agent);
  formCategory.value = agent.category;
  formInheritTools.value = !agent.is_main && agent.tools.includes("*");
  formApprovalPolicy.value = agent.approval_policy || "bubble";
  formMemoryAccess.value = agent.memory_access || "";
  initialMemoryAccess.value = agent.memory_access || "";
  const sb = agent.skill_binding;
  formSkillMode.value = sb?.mode === "explicit" || (!agent.is_main && (agent.skills?.length || 0) > 0) ? "explicit" : "none";
  formSkillPreload.value = Boolean(sb?.preload);
  formMcpMode.value = agent.mcp_binding?.mode || "none";
  selectedMcpSlugs.value = [...(agent.mcp_binding?.slugs || [])];
  mcpSearch.value = "";
  formDescription.value = agent.description || "";
  formInstructions.value = agent.is_main ? "" : agent.instructions;
  formResolvedPrompt.value = agent.resolved_system_prompt || "";
  applyStoredThinking(agent);
  selectedTools.value = agent.tools.filter((tool) => tool !== "*");
  selectedSkills.value = [...(agent.skills || [])];
  toolSearch.value = "";
  skillSearch.value = "";
  showForm.value = true;
}

function cancelForm() {
  showForm.value = false;
  editingId.value = null;
}

async function handleSubmit() {
  submitting.value = true;
  error.value = null;
  try {
    let saved: AgentConfig | null = null;
    if (editingId.value) {
      const payload: Parameters<typeof updateAgent>[1] = {
        name: formName.value.trim(),
        description: formDescription.value.trim(),
        tools:
          !editingMain.value && formInheritTools.value
            ? ["*"]
            : selectedTools.value,
      };
      if (formMemoryAccess.value !== initialMemoryAccess.value) {
        payload.memory_access = (formMemoryAccess.value || null) as MemoryAccess | null;
      }
      if (editingMain.value) {
        payload.skills = selectedSkills.value;
      } else {
        Object.assign(payload, llmPayload(), {
          instructions: formInstructions.value.trim(),
          role_kind: formRoleKind.value,
          approval_policy: formApprovalPolicy.value,
          skill_binding: {
            mode: formSkillMode.value,
            ids: formSkillMode.value === "explicit" ? selectedSkills.value : [],
            preload: formSkillMode.value === "explicit" ? formSkillPreload.value : false,
          },
          mcp_binding: {
            mode: formMcpMode.value,
            slugs: formMcpMode.value === "explicit" ? selectedMcpSlugs.value : [],
          },
        });
      }
      saved = await updateAgent(editingId.value, payload);
    } else {
      const roleKind =
        formRoleKind.value === "primary" ? "specialist" : formRoleKind.value;
      const category = categoryForRoleKind(roleKind);
      const llm = llmPayload();
      saved = await createAgent({
        name: formName.value.trim(),
        description: formDescription.value.trim(),
        instructions: formInstructions.value.trim(),
        tools: formInheritTools.value ? ["*"] : selectedTools.value,
        skills: formSkillMode.value === "explicit" ? selectedSkills.value : [],
        scope: formScope.value,
        category: category === "main" ? "worker" : category,
        role_kind: roleKind,
        approval_policy: formApprovalPolicy.value,
        ...(formMemoryAccess.value ? { memory_access: formMemoryAccess.value as MemoryAccess } : {}),
        skill_binding: {
          mode: formSkillMode.value,
          ids: formSkillMode.value === "explicit" ? selectedSkills.value : [],
          preload: formSkillMode.value === "explicit" ? formSkillPreload.value : false,
        },
        mcp_binding: {
          mode: formMcpMode.value,
          slugs: formMcpMode.value === "explicit" ? selectedMcpSlugs.value : [],
        },
        agent_id: formScope.value === "public" ? formAgentId.value.trim() || undefined : undefined,
        model: llm.model || undefined,
        thinking_enabled: llm.thinking_enabled,
        thinking_effort: llm.thinking_effort,
      });
    }
    if (!saved) return;
    cancelForm();
    await fetchAgents("all");
  } catch (exc) {
    error.value =
      exc instanceof Error
        ? exc.message
        : t(editingId.value ? "common.error.updateAgent" : "common.error.createAgent");
  } finally {
    submitting.value = false;
  }
}

async function handleToggleActive(agent: AgentConfig) {
  if (agent.is_main) return;
  await updateAgent(agent.agent_id, { is_active: !agent.is_active });
  await fetchAgents("all");
}

function handleDocClick(event: MouseEvent) {
  if (openMenuId.value === null) return;
  const target = event.target as HTMLElement;
  if (target.closest(".ac-menu-wrap")) return;
  openMenuId.value = null;
}

function toggleMenu(id: string) {
  openMenuId.value = openMenuId.value === id ? null : id;
}

function closeMenu() {
  openMenuId.value = null;
}

function onMenuEdit(agent: AgentConfig) {
  closeMenu();
  startEdit(agent);
}

async function onMenuToggleActive(agent: AgentConfig) {
  closeMenu();
  await handleToggleActive(agent);
}

onMounted(() => {
  document.addEventListener("click", handleDocClick);
  void Promise.all([fetchAgents("all"), fetchCapabilityOptions(), loadModelOptions()]);
});

onUnmounted(() => {
  document.removeEventListener("click", handleDocClick);
});
</script>

<style scoped>
.admin-agents {
  width: 100%;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1rem;
  margin-bottom: 1.15rem;
}
.page-title {
  margin: 0;
  font-size: 1.35rem;
  font-weight: 650;
  letter-spacing: var(--track-tight, -0.018em);
  color: var(--ink);
}
.page-sub {
  margin: 0.35rem 0 0;
  font-size: 0.875rem;
  color: var(--muted);
  line-height: 1.45;
  max-width: 36rem;
}
.create-btn {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  flex: none;
  border: 1px solid var(--ink);
  background: var(--ink);
  color: var(--bg, #fff);
  font: inherit;
  font-size: 0.82rem;
  font-weight: 550;
  letter-spacing: 0.01em;
  padding: 0.5rem 0.9rem;
  border-radius: 999px;
  cursor: pointer;
  transition: opacity 0.15s ease, transform 0.15s ease;
}
.create-btn:hover {
  opacity: 0.88;
}
.create-btn:active {
  transform: scale(0.98);
}

.cat-switch {
  margin-bottom: 1.25rem;
}
.cat-tab-count {
  font-size: 0.75rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
  min-width: 1.25rem;
  text-align: center;
  padding: 0.05rem 0.35rem;
  border-radius: 999px;
  background: var(--surface-3, var(--surface-2));
}
button.active .cat-tab-count {
  background: var(--blue-soft);
  color: var(--blue);
}

.state-msg {
  margin: 1.5rem 0;
}

.category-stack {
  display: flex;
  flex-direction: column;
  gap: 1.75rem;
}
.section-head {
  display: flex;
  align-items: baseline;
  gap: 0.55rem;
  margin-bottom: 0.75rem;
}
.section-title {
  margin: 0;
  font-size: 0.95rem;
  font-weight: 600;
  color: var(--ink);
}
.section-meta {
  font-size: 0.8rem;
  color: var(--muted);
}

.agent-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(17.5rem, 1fr));
  gap: 0.85rem;
}
.agent-grid.is-main {
  grid-template-columns: 1fr;
}

.agent-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
  min-height: 9.5rem;
  padding: 0.95rem 1rem;
  border: 1px solid var(--line);
  border-radius: var(--r-lg, 14px);
  background: var(--bg);
  cursor: pointer;
  outline: none;
  transition:
    border-color 0.18s ease,
    box-shadow 0.18s ease,
    transform 0.18s ease;
}
.agent-card:hover,
.agent-card:focus-visible {
  border-color: var(--line-strong);
  box-shadow: var(--shadow-md);
  transform: translateY(-2px);
}
.agent-card:has(.ac-dropdown) {
  z-index: 10;
}
.agent-card.featured {
  min-height: 0;
}
@media (min-width: 720px) {
  .agent-card.featured {
    flex-direction: row;
    align-items: center;
    gap: 1.25rem;
  }
  .agent-card.featured .ac-top {
    flex: 1;
    min-width: 0;
  }
  .agent-card.featured .ac-desc {
    min-height: 0;
    -webkit-line-clamp: 1;
    line-clamp: 1;
  }
  .agent-card.featured .ac-foot {
    margin-top: 0;
    flex: none;
  }
}

.ac-top {
  display: flex;
  align-items: flex-start;
  gap: 0.7rem;
}
.ac-ic {
  width: 38px;
  height: 38px;
  flex: none;
  display: grid;
  place-items: center;
  border-radius: 10px;
  background: var(--blue-soft);
  color: var(--blue);
}
.agent-card:hover .ac-ic {
  background: var(--blue-soft);
  color: var(--blue);
}
.ac-grow {
  flex: 1;
  min-width: 0;
}
.ac-title-row {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-width: 0;
}
.ac-name {
  margin: 0;
  min-width: 0;
  font-size: 0.92rem;
  font-weight: 640;
  letter-spacing: var(--track-tight, -0.018em);
  color: var(--ink);
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ac-status {
  flex: none;
  font-size: 0.68rem;
  font-weight: 600;
  letter-spacing: 0.02em;
  padding: 0.12rem 0.4rem;
  border-radius: 999px;
  line-height: 1.3;
}
.ac-status[data-active="1"] {
  color: var(--ok);
  background: var(--ok-soft);
}
.ac-status[data-active="0"] {
  color: var(--danger, var(--err));
  background: color-mix(in srgb, var(--danger, var(--err)) 12%, var(--bg));
}
.ac-desc {
  margin: 0.2rem 0 0;
  font-size: 0.78rem;
  line-height: 1.45;
  color: var(--muted);
  min-height: calc(1.45em * 2);
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  overflow: hidden;
  word-break: break-word;
}

.ac-menu-wrap {
  position: relative;
  flex: none;
  margin-left: auto;
}
.ac-menu-btn {
  width: 28px;
  height: 28px;
  border: none;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  border-radius: 999px;
  padding: 0;
  display: inline-grid;
  place-items: center;
  opacity: 0.4;
  transition: opacity 0.15s ease, background 0.15s ease, color 0.15s ease;
}
.agent-card:hover .ac-menu-btn,
.ac-menu-btn.active {
  opacity: 1;
}
@media (hover: none) {
  .ac-menu-btn {
    opacity: 1;
  }
}
.ac-menu-btn:hover,
.ac-menu-btn.active {
  background: var(--surface-2);
  color: var(--ink);
}
.ac-dropdown {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  z-index: 20;
  min-width: 8.5rem;
  display: grid;
  gap: 2px;
  padding: 6px;
  border: 1px solid var(--menu-line, var(--line));
  border-radius: 18px;
  background: var(--menu-bg, var(--bg));
  box-shadow: var(--shadow-md);
}
.ac-dropdown-item {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  border: none;
  background: transparent;
  color: var(--ink-2);
  cursor: pointer;
  padding: 0.5rem 0.65rem;
  border-radius: 12px;
  font: inherit;
  font-size: 0.82rem;
  text-align: left;
}
.ac-dropdown-item:hover {
  background: var(--surface-2);
  color: var(--ink);
}
.ac-dropdown-item.danger {
  color: var(--danger, var(--err));
}
.ac-dropdown-item.danger:hover {
  background: color-mix(in srgb, var(--danger, var(--err)) 8%, var(--bg));
}
.ac-dropdown-item.success {
  color: var(--ok);
}
.ac-dropdown-item.success:hover {
  background: color-mix(in srgb, var(--ok) 10%, var(--bg));
  color: var(--ok);
}

.ac-foot {
  display: flex;
  align-items: center;
  margin-top: auto;
}
.ac-meta {
  font-size: 0.75rem;
  color: var(--muted-2);
}

.dialog-form {
  display: flex;
  flex-direction: column;
  gap: 0.15rem;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  margin-bottom: 0.85rem;
}
.field > span {
  font-size: 0.82rem;
  font-weight: 600;
  color: var(--ink-2);
}
.field-hint {
  margin: 0;
  font-size: 0.78rem;
  color: var(--muted);
  line-height: 1.4;
}
.field--nested {
  margin-bottom: 0;
}
.thinking-panel {
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
  margin: -0.15rem 0 0.85rem;
  padding: 0.7rem 0.8rem;
  border: 1px solid var(--line);
  border-radius: var(--r-sm, 7px);
  background: var(--surface-2);
}
.thinking-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  font-size: 0.82rem;
  font-weight: 600;
  color: var(--ink-2);
}
.tool-tag-frozen {
  background: var(--surface-2);
  color: var(--ink-2);
}
.frozen-tools {
  max-height: 7.5rem;
  overflow: auto;
  padding: 0.35rem 0;
}
.tool-option-pack {
  border-left: 3px solid color-mix(in srgb, var(--ok) 55%, var(--muted));
}
.inline-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.75rem;
}
.form-textarea {
  min-height: 8rem;
  resize: vertical;
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 0.85rem;
  line-height: 1.5;
}
.prompt-preview {
  margin: 0;
  max-height: 22rem;
  overflow: auto;
  padding: 0.75rem 0.85rem;
  border-radius: var(--r-sm, 7px);
  border: 1px solid var(--line);
  background: var(--surface-2);
  color: var(--ink-2);
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 0.78rem;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}
.readonly-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.6rem;
  margin-bottom: 0.85rem;
  padding: 0.7rem 0.8rem;
  border-radius: var(--r-sm, 7px);
  background: var(--surface-2);
  border: 1px solid var(--line);
}
.readonly-item {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  min-width: 0;
  font-size: 0.85rem;
}
.readonly-item code {
  font-family: var(--mono), ui-monospace, monospace;
  font-size: 0.78rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.templates-line {
  margin: 0;
  font-size: 0.85rem;
  color: var(--ink-2);
  line-height: 1.45;
}

.tool-selector {
  position: relative;
}
.selected-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 0.3rem;
  margin-top: 0.4rem;
}
.tool-tag {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.2rem 0.6rem;
  border-radius: var(--r-pill, 999px);
  background: var(--blue-soft);
  color: var(--blue-press);
  font-size: 0.78rem;
}
.tool-tag-remove {
  border: none;
  background: transparent;
  cursor: pointer;
  font-size: 0.9rem;
  line-height: 1;
  color: inherit;
  opacity: 0.7;
}
.tool-tag-remove:hover {
  opacity: 1;
}
.tool-dropdown {
  max-height: 11rem;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 14px;
  margin-top: 0.45rem;
  background: var(--bg);
}
.tool-option {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.4rem 0.65rem;
  cursor: pointer;
  font-size: 0.85rem;
  gap: 0.5rem;
}
.tool-option:hover {
  background: var(--surface-2);
}
.tool-option-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
  color: var(--ink);
}
.skill-layer-pill {
  font-size: 0.7rem;
  font-weight: 500;
  padding: 1px 6px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent, #2563eb) 12%, transparent);
  color: var(--accent, #2563eb);
}
.tool-option-desc {
  color: var(--muted);
  font-size: 0.78rem;
  text-align: right;
  max-width: 16rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.err {
  color: var(--err);
  margin: 0 0 0.75rem;
}
.muted {
  color: var(--muted);
}

@media (max-width: 640px) {
  .page-head {
    flex-direction: column;
  }
  .create-btn {
    align-self: flex-start;
  }
  .inline-fields,
  .readonly-row {
    grid-template-columns: 1fr;
  }
  .agent-grid {
    grid-template-columns: 1fr;
  }
}
</style>
