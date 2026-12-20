<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasMenu, { type AtlasMenuItem } from "@/components/common/AtlasMenu.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasPagination from "@/components/common/AtlasPagination.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import BaseDialog from "@/components/BaseDialog.vue";
import ProjectMembersDialog from "@/components/ProjectMembersDialog.vue";
import { useProjectMembers, type DeletionImpact } from "@/composables/useProjectMembers";
import { useProjects } from "@/composables/useProjects";
import { t } from "@/i18n";
import { formatDateTime, formatRunClock } from "@/lib/formatTime";
import { publicName } from "@/lib/publicName";
import { useAuthStore } from "@/stores/auth";
import type { ProjectItem, ProjectListScope, ProjectUserLabel } from "@/types/project";

const router = useRouter();
const auth = useAuthStore();
const {
  projects,
  total,
  loading,
  error,
  fetchProjectsPage,
  createProject,
  updateProject,
  deleteProject,
} = useProjects();
const { deletionImpact } = useProjectMembers();

const search = ref("");
/** 当前页从 1 开始（与 AtlasPagination 一致） */
const currentPage = ref(1);
const pageSize = ref(20);
const PROJECT_NAME_MAX = 20;

const creating = ref(false);
const showCreate = ref(false);
const newName = ref("");
const newDesc = ref("");
const nameInputRef = ref<HTMLInputElement | null>(null);
const scope = ref<ProjectListScope>("all");
const scopeOptions = computed(() =>
  (["all", "owned", "joined"] as const).map((value) => ({
    value,
    label: t(`portal.projects.scope.${value}`),
  })),
);

// 编辑对话框状态
const showEdit = ref(false);
const editing = ref(false);
const editId = ref("");
const editName = ref("");
const editDesc = ref("");
const editCreatedAt = ref("");
const editNameRef = ref<HTMLInputElement | null>(null);

// 删除确认对话框状态
const showDelete = ref(false);
const deleting = ref(false);
const deleteId = ref("");
const deleteName = ref("");
const deleteConfirm = ref("");
const deleteImpact = ref<DeletionImpact | null>(null);
const deleteNameMatches = computed(() => deleteConfirm.value.trim() === deleteName.value.trim());

// 成员与邀请对话框
const membersProject = ref<ProjectItem | null>(null);

function isOwner(project: ProjectItem): boolean {
  return project.owner_id === auth.userId;
}

function openMembersDialog(project: ProjectItem) {
  membersProject.value = project;
  closeMenu();
}

// 省略号下拉菜单状态
const openMenuId = ref<string | null>(null);

function handleDocClick(event: MouseEvent) {
  if (openMenuId.value === null) return;
  const target = event.target as HTMLElement;
  if (target.closest(".pc-menu-wrap")) return;
  openMenuId.value = null;
}

function projectDescription(project: ProjectItem): string {
  const raw =
    typeof project.settings?.description === "string" ? project.settings.description.trim() : "";
  if (!raw || raw === project.name.trim()) return "";
  return raw;
}

function projectActivityTime(project: ProjectItem): string {
  return project.last_activity_at || project.updated_at || project.created_at;
}

function projectTimestampLabel(project: ProjectItem): string {
  return formatRunClock(projectActivityTime(project));
}

function projectTimestampTitle(project: ProjectItem): string {
  return formatDateTime(projectActivityTime(project));
}

function unreadCount(project: ProjectItem): number {
  return Math.max(0, Math.trunc(project.unread_session_count ?? 0));
}

function unreadBadgeText(count: number): string {
  return count > 99 ? "99+" : String(count);
}

function loadPage() {
  void fetchProjectsPage(currentPage.value, pageSize.value, search.value, scope.value);
}

onMounted(() => {
  document.addEventListener("click", handleDocClick);
});

watch([currentPage, pageSize], loadPage, { immediate: true });

onUnmounted(() => {
  document.removeEventListener("click", handleDocClick);
});

watch(showCreate, async (open) => {
  if (!open) return;
  await nextTick();
  nameInputRef.value?.focus();
});

watch(showEdit, async (open) => {
  if (!open) return;
  await nextTick();
  editNameRef.value?.focus();
});

const emptyText = computed(() =>
  scope.value === "all" ? t("portal.projects.empty") : t(`portal.projects.scopeEmpty.${scope.value}`),
);

function switchScope(value: ProjectListScope) {
  if (scope.value === value) return;
  scope.value = value;
  onSearch();
}

function memberName(member: ProjectUserLabel): string {
  return publicName(member.nickname);
}

/** 我加入的，或我创建且已有他人加入的项目，都显示团队样式。 */
function isTeam(project: ProjectItem): boolean {
  return !isOwner(project) || (project.member_count ?? 1) > 1;
}

function teamHint(project: ProjectItem): string | undefined {
  if (!isOwner(project)) return t("portal.projects.joinedHint");
  if (isTeam(project)) return t("portal.projects.teamHint", { count: project.member_count ?? 1 });
  return undefined;
}

function memberTitle(project: ProjectItem, member: ProjectUserLabel): string {
  const name = memberName(member);
  return member.user_id === project.owner_id ? t("portal.projects.ownerName", { name }) : name;
}

function onSearch() {
  if (currentPage.value !== 1) {
    currentPage.value = 1;
    return;
  }
  loadPage();
}

function openProject(id: string) {
  void router.push({ path: "/agent", query: { project: id } });
}

function openCreateDialog() {
  newName.value = "";
  newDesc.value = "";
  showCreate.value = true;
}

function closeCreateDialog() {
  showCreate.value = false;
  newName.value = "";
  newDesc.value = "";
}

async function submitCreate() {
  const name = newName.value.trim();
  if (!name) return;
  creating.value = true;
  try {
    const project = await createProject(name, newDesc.value.trim());
    if (project) {
      closeCreateDialog();
      openProject(project.id);
    }
  } finally {
    creating.value = false;
  }
}

/** 中文输入法组字时回车用于上屏，不能当作提交。 */
function onNameKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key !== "Enter") return;
  event.preventDefault();
  void submitCreate();
}

function toggleMenu(id: string) {
  openMenuId.value = openMenuId.value === id ? null : id;
}

function projectMenuItems(project: ProjectItem): AtlasMenuItem[] {
  const items: AtlasMenuItem[] = [
    { id: "members", icon: "i-members", label: t("portal.projects.members") },
  ];
  if (isOwner(project)) {
    items.push(
      { id: "edit", icon: "i-pencil", label: t("portal.projects.edit") },
      { id: "delete", icon: "i-trash", label: t("portal.projects.remove"), danger: true },
    );
  }
  return items;
}

function onProjectMenu(project: ProjectItem, id: string) {
  if (id === "members") openMembersDialog(project);
  else if (id === "edit") openEditDialog(project);
  else if (id === "delete") openDeleteDialog(project);
}

function closeMenu() {
  openMenuId.value = null;
}

function openEditDialog(project: ProjectItem) {
  editId.value = project.id;
  editName.value = project.name.slice(0, PROJECT_NAME_MAX);
  editDesc.value = projectDescription(project);
  editCreatedAt.value = project.created_at;
  showEdit.value = true;
  closeMenu();
}

function closeEditDialog() {
  showEdit.value = false;
}

async function submitEdit() {
  const name = editName.value.trim();
  if (!name) return;
  editing.value = true;
  try {
    const updated = await updateProject(editId.value, {
      name,
      description: editDesc.value.trim(),
    });
    if (updated) {
      closeEditDialog();
      loadPage();
    }
  } finally {
    editing.value = false;
  }
}

function openDeleteDialog(project: ProjectItem) {
  deleteId.value = project.id;
  deleteName.value = project.name;
  deleteConfirm.value = "";
  deleteImpact.value = null;
  showDelete.value = true;
  closeMenu();
  const id = project.id;
  deletionImpact(id)
    .then((impact) => {
      if (deleteId.value === id) deleteImpact.value = impact;
    })
    .catch(() => undefined);
}

function closeDeleteDialog() {
  showDelete.value = false;
}

async function submitDelete() {
  if (!deleteNameMatches.value) return;
  deleting.value = true;
  try {
    const ok = await deleteProject(deleteId.value, deleteConfirm.value.trim());
    if (!ok) return;
    closeDeleteDialog();
    const maxPage = Math.max(1, Math.ceil(total.value / pageSize.value));
    if (currentPage.value > maxPage) {
      currentPage.value = maxPage;
    } else {
      loadPage();
    }
  } finally {
    deleting.value = false;
  }
}

function onEditKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key !== "Enter") return;
  event.preventDefault();
  void submitEdit();
}
</script>

<template>
  <main class="main">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <div class="pagehead-copy">
            <h1>{{ t("portal.routes.projects") }}</h1>
          </div>
          <div class="pagehead-actions">
            <div class="minirow">
              <div class="m">
                <div class="v">{{ total }}</div>
                <div class="l">{{ t("portal.projects.statTotal") }}</div>
              </div>
            </div>
            <button class="btn primary pill" @click="openCreateDialog">
              <AtlasIcon name="i-plus" size="sm" /> {{ t("portal.projects.create") }}
            </button>
          </div>
        </div>
        <div class="pagehead-tools">
          <AtlasSearch
            v-model="search"
            class="pagehead-search"
            :placeholder="t('portal.projects.searchPlaceholder')"
            @update:modelValue="onSearch"
          />
          <AtlasPillSwitch
            :count="scopeOptions.length"
            :index="scopeOptions.findIndex((option) => option.value === scope)"
          >
            <button
              v-for="option in scopeOptions"
              :key="option.value"
              type="button"
              role="tab"
              :class="{ active: scope === option.value }"
              :aria-selected="scope === option.value"
              @click="switchScope(option.value)"
            >
              {{ option.label }}
            </button>
          </AtlasPillSwitch>
        </div>
      </div>

      <div class="wrap">
        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading && !projects.length" class="state">{{ t("common.loading") }}</div>
        <div v-else-if="!projects.length" class="state">
          <AtlasIcon name="i-folder" />
          <div>{{ emptyText }}</div>
        </div>

        <div v-else class="cardgrid">
          <div
            v-for="project in projects"
            :key="project.id"
            class="pcard"
            role="button"
            tabindex="0"
            @click="openProject(project.id)"
            @keydown.enter="openProject(project.id)"
          >
            <div class="pc-top">
              <div
                class="pc-ic b"
                :class="{ joined: isTeam(project) }"
                :title="teamHint(project)"
              >
                <AtlasIcon name="i-folder" size="lg" />
                <span v-if="isTeam(project)" class="pc-ic-badge" aria-hidden="true">
                  <AtlasIcon name="i-members" size="sm" />
                </span>
              </div>
              <div class="grow">
                <h3>{{ project.name }}</h3>
                <div class="pc-desc">{{ projectDescription(project) }}</div>
              </div>
              <div class="pc-menu-wrap" @click.stop>
                <button
                  type="button"
                  class="pc-menu-btn"
                  :class="{ active: openMenuId === project.id }"
                  :aria-label="t('portal.projects.menuLabel')"
                  @click="toggleMenu(project.id)"
                >
                  <AtlasIcon name="i-dots" size="sm" />
                </button>
                <AtlasMenu
                  v-if="openMenuId === project.id"
                  class="pc-dropdown"
                  :items="projectMenuItems(project)"
                  @select="onProjectMenu(project, $event)"
                />
              </div>
            </div>
            <div class="pc-foot">
              <div class="pc-people">
                <div
                  class="astack"
                  :title="t('portal.projects.memberCount', { count: project.member_count ?? 1 })"
                >
                  <span
                    v-for="member in project.members_preview || []"
                    :key="member.user_id"
                    :class="{ owner: member.user_id === project.owner_id }"
                    :title="memberTitle(project, member)"
                  >
                    <img
                      v-if="member.avatar_url"
                      class="astack-img"
                      :src="member.avatar_url"
                      :alt="memberName(member)"
                    />
                    <template v-else>{{ memberName(member).slice(0, 1).toUpperCase() }}</template>
                  </span>
                </div>
              </div>
              <div class="pc-foot-meta">
                <span
                  v-if="unreadCount(project) > 0"
                  class="pc-unread"
                  :class="{ 'pc-unread--multi': unreadCount(project) > 1 }"
                  :data-tone="project.unread_tone || 'done'"
                  :title="t('portal.projects.unreadSessions', { count: unreadCount(project) })"
                  :aria-label="t('portal.projects.unreadSessions', { count: unreadCount(project) })"
                >
                  <span class="pc-unread-dot" aria-hidden="true" />
                  <span v-if="unreadCount(project) > 1" class="pc-unread-count">{{
                    unreadBadgeText(unreadCount(project))
                  }}</span>
                </span>
                <span class="pc-created" :title="projectTimestampTitle(project)">{{
                  projectTimestampLabel(project)
                }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div v-if="total > 0" class="page-foot">
      <AtlasPagination
        v-model:page="currentPage"
        v-model:page-size="pageSize"
        :total="total"
      />
    </div>

    <!-- 新建项目对话框 -->
    <BaseDialog
      class="project-form-dialog"
      :open="showCreate"
      :title="t('portal.projects.create')"
      @close="closeCreateDialog"
    >
      <label class="atlas-label">
        <span class="name-label-row">
          <span class="field-label">{{ t("portal.projects.nameLabel") }}</span>
          <span class="name-char-count">{{ newName.length }}/{{ PROJECT_NAME_MAX }}</span>
        </span>
        <input
          ref="nameInputRef"
          v-model="newName"
          class="atlas-input create-name-input"
          type="text"
          :maxlength="PROJECT_NAME_MAX"
          :placeholder="t('portal.projects.namePlaceholder')"
          @keydown="onNameKeydown"
        />
      </label>
      <label class="atlas-label">
        <span class="field-label">{{ t("portal.projects.descLabel") }}</span>
        <textarea
          v-model="newDesc"
          class="atlas-input create-desc-input"
          rows="6"
          :placeholder="t('portal.projects.descPlaceholder')"
        />
      </label>
      <template #footer>
        <button type="button" class="atlas-btn atlas-btn-ghost" @click="closeCreateDialog">
          {{ t("common.cancel") }}
        </button>
        <button
          type="button"
          class="atlas-btn atlas-btn-primary"
          :disabled="creating || !newName.trim()"
          @click="submitCreate"
        >
          {{ creating ? t("common.creating") : t("common.create") }}
        </button>
      </template>
    </BaseDialog>

    <!-- 编辑项目对话框 -->
    <BaseDialog
      class="project-form-dialog"
      :open="showEdit"
      :title="t('portal.projects.edit')"
      @close="closeEditDialog"
    >
      <label class="atlas-label">
        <span class="name-label-row">
          <span class="field-label">{{ t("portal.projects.nameLabel") }}</span>
          <span class="name-char-count">{{ editName.length }}/{{ PROJECT_NAME_MAX }}</span>
        </span>
        <input
          ref="editNameRef"
          v-model="editName"
          class="atlas-input edit-name-input"
          type="text"
          :maxlength="PROJECT_NAME_MAX"
          :placeholder="t('portal.projects.nameLabel')"
          @keydown="onEditKeydown"
        />
      </label>
      <label class="atlas-label">
        <span class="field-label">{{ t("portal.projects.descLabel") }}</span>
        <textarea
          v-model="editDesc"
          class="atlas-input edit-desc-input"
          rows="6"
          :placeholder="t('portal.projects.descPlaceholder')"
        />
      </label>
      <div v-if="editCreatedAt" class="edit-created-at">
        {{ t("portal.projects.createdAt", { date: formatDateTime(editCreatedAt) }) }}
      </div>
      <template #footer>
        <button type="button" class="atlas-btn atlas-btn-ghost" @click="closeEditDialog">
          {{ t("common.cancel") }}
        </button>
        <button
          type="button"
          class="atlas-btn atlas-btn-primary"
          :disabled="editing || !editName.trim()"
          @click="submitEdit"
        >
          {{ editing ? t("common.saving") : t("common.save") }}
        </button>
      </template>
    </BaseDialog>

    <ProjectMembersDialog
      :open="membersProject !== null"
      :project-id="membersProject?.id ?? null"
      :project-name="membersProject?.name ?? ''"
      @close="membersProject = null"
      @changed="loadPage"
      @left="loadPage"
    />

    <!-- 删除确认对话框 -->
    <BaseDialog
      :open="showDelete"
      :title="t('common.confirmDelete')"
      size="sm"
      @close="closeDeleteDialog"
    >
      <p class="delete-warn">
        {{ t("portal.projects.deletePrefix") }}<strong>{{ deleteName }}</strong
        >{{ t("portal.projects.deleteSuffix") }}
      </p>
      <ul class="delete-impact">
        <li v-if="deleteImpact">
          {{
            t("portal.projects.deleteImpact", {
              members: deleteImpact.member_count,
              sessions: deleteImpact.session_count,
              files: deleteImpact.shared_file_count,
            })
          }}
        </li>
        <li>{{ t("portal.projects.deleteScope") }}</li>
        <li>{{ t("portal.projects.deleteNoRestore") }}</li>
      </ul>
      <label class="delete-confirm">
        <span>{{ t("portal.projects.deleteTypeName", { name: deleteName }) }}</span>
        <input
          v-model="deleteConfirm"
          class="atlas-input"
          :placeholder="deleteName"
          autocomplete="off"
          @keydown.enter.prevent="submitDelete"
        />
      </label>
      <template #footer>
        <button type="button" class="atlas-btn atlas-btn-ghost" @click="closeDeleteDialog">
          {{ t("common.cancel") }}
        </button>
        <button
          type="button"
          class="atlas-btn atlas-btn-danger"
          :disabled="deleting || !deleteNameMatches"
          @click="submitDelete"
        >
          {{ deleting ? t("common.deleting") : t("common.confirmDelete") }}
        </button>
      </template>
    </BaseDialog>
  </main>
</template>

<style scoped>
.project-form-dialog :deep(.dialog) {
  width: min(100%, 40rem);
}

.field-label {
  font-weight: 650;
  color: var(--ink, var(--atlas-fg));
}

.name-label-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.75rem;
}

.name-char-count {
  font-size: 0.75rem;
  font-weight: 400;
  color: var(--atlas-fg-muted);
  font-variant-numeric: tabular-nums;
}

.create-desc-input,
.edit-desc-input {
  resize: none;
  overflow-y: auto;
  font-family: inherit;
}

.edit-created-at {
  font-size: 0.78rem;
  color: var(--atlas-fg-muted);
  font-variant-numeric: tabular-nums;
}

.delete-warn {
  margin: 0;
  line-height: 1.6;
  color: var(--atlas-fg-muted, inherit);
}

.delete-impact {
  margin: 0.6rem 0 0;
  padding-left: 1.1rem;
  display: grid;
  gap: 0.25rem;
  font-size: 0.85rem;
  line-height: 1.5;
  color: var(--atlas-fg-muted);
}

.delete-confirm {
  display: grid;
  gap: 0.35rem;
  margin-top: 0.8rem;
  font-size: 0.85rem;
}

.pc-ic.joined {
  position: relative;
}

.pc-ic-badge {
  position: absolute;
  right: -4px;
  bottom: -4px;
  display: grid;
  place-items: center;
  width: 17px;
  height: 17px;
  border: 2px solid var(--bg);
  border-radius: 50%;
  background: var(--blue);
  color: #fff;
}

.pc-ic-badge :deep(svg) {
  width: 10px;
  height: 10px;
}

.pc-foot {
  gap: 8px;
}

.pc-foot-meta {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  flex-shrink: 0;
}

.pc-unread {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--blue);
}

.pc-unread[data-tone="bad"] {
  color: var(--err);
}

.pc-unread--multi {
  height: 18px;
  padding: 0 6px;
  border-radius: 999px;
  background: color-mix(in srgb, currentColor 12%, transparent);
}

.pc-unread-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
  flex: none;
}

.pc-unread-count {
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.pc-created {
  flex-shrink: 0;
}

.pc-people {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
}


.pagehead-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 12px;
  margin: 12px 0 4px;
}

.pagehead-tools .pagehead-search {
  flex: 1 1 280px;
}

.delete-warn strong {
  color: var(--atlas-fg, inherit);
}
</style>
