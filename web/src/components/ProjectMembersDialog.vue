<template>
  <BaseDialog
    :open="open"
    :title="t('projectMembers.title', { name: projectName })"
    size="lg"
    @close="$emit('close')"
  >
    <div v-if="loading" class="atlas-hint">{{ t("common.loading") }}</div>
    <div v-else class="pm">
      <p v-if="error" class="pm-error">{{ error }}</p>

      <section class="pm-section">
        <header class="pm-head">
          <h4>{{ t("projectMembers.membersTitle") }}</h4>
          <span class="pm-count">{{ members.length }}</span>
        </header>
        <ul class="pm-list">
          <li v-for="member in members" :key="member.user_id" class="pm-row">
            <span class="pm-avatar" :class="{ owner: member.role === 'owner' }">
              {{ initial(member) }}
            </span>
            <span class="pm-main">
              <span class="pm-name">
                {{ publicName(member.nickname) }}
                <span v-if="member.display_identifier" class="pm-ident">{{ member.display_identifier }}</span>
                <span v-if="member.is_me" class="pm-me">{{ t("projectMembers.me") }}</span>
              </span>
              <span class="pm-sub">
                {{ t("projectMembers.joinedAt", { date: formatDate(member.added_at) }) }}
              </span>
            </span>
            <span class="pm-badge" :class="member.role">{{ roleLabel(member.role) }}</span>
            <span v-if="isOwner" class="pm-more">
              <button
                v-if="member.role !== 'owner'"
                type="button"
                class="pm-more-btn"
                :class="{ active: menu?.member.user_id === member.user_id }"
                :aria-label="t('projectMembers.moreActions')"
                :title="t('projectMembers.moreActions')"
                @click="toggleMenu(member, $event)"
              >
                <AtlasIcon name="i-dots" size="sm" />
              </button>
            </span>
          </li>
        </ul>
        <p v-if="notice" class="pm-notice">{{ notice }}</p>
      </section>

      <Teleport to="body">
        <div v-if="menu" ref="menuRef" class="pm-menu" :style="menu.style" role="menu">
          <button type="button" class="pm-menu-item" role="menuitem" @click="pickAction('transfer')">
            {{ t("projectMembers.transfer") }}
          </button>
          <button
            type="button"
            class="pm-menu-item danger"
            role="menuitem"
            @click="pickAction('remove')"
          >
            {{ t("projectMembers.remove") }}
          </button>
        </div>
      </Teleport>

      <section v-if="isOwner && joinRequests.length" class="pm-section">
        <header class="pm-head">
          <h4>{{ t("projectMembers.requestsTitle") }}</h4>
          <span class="pm-count">{{ joinRequests.length }}</span>
        </header>
        <ul class="pm-list">
          <li v-for="item in joinRequests" :key="item.id" class="pm-row">
            <span class="pm-avatar">{{ initial(item.user) }}</span>
            <span class="pm-main">
              <span class="pm-name">
                {{ publicName(item.user.nickname) }}
                <span v-if="item.user.display_identifier" class="pm-ident">{{ item.user.display_identifier }}</span>
              </span>
              <span class="pm-sub">
                {{ t("projectMembers.requestedAt", { date: formatDateTime(item.created_at) }) }}
              </span>
            </span>
            <span class="pm-actions">
              <button
                type="button"
                class="pm-action danger"
                :disabled="deciding === item.id"
                @click="decide(item.id, false)"
              >
                {{ t("projectMembers.reject") }}
              </button>
              <button
                type="button"
                class="pm-action accent"
                :disabled="deciding === item.id"
                @click="decide(item.id, true)"
              >
                {{ t("projectMembers.approve") }}
              </button>
            </span>
          </li>
        </ul>
      </section>

      <section v-if="isOwner" class="pm-section">
        <header class="pm-head">
          <h4>{{ t("projectMembers.invitesHeading") }}</h4>
        </header>
        <div class="pm-invite">
          <div class="pm-invite-row">
            <span class="pm-invite-label">
              {{ t("projectMembers.joinModeLabel") }}
              <span class="pm-invite-ttl">
                {{ t("projectMembers.linkTtl", { days: inviteSettings?.ttl_days ?? 7 }) }}
              </span>
            </span>
            <div class="pm-invite-actions">
              <div class="pm-join-mode">
                <AtlasSelect
                  :model-value="joinMode"
                  :options="joinModeOptions"
                  size="sm"
                  @update:model-value="changeJoinMode"
                />
              </div>
              <button
                type="button"
                class="atlas-btn atlas-btn-ghost pm-reset"
                :disabled="resetting || copying"
                @click="resetInvite"
              >
                {{ t("projectMembers.resetLink") }}
              </button>
              <button
                type="button"
                class="btn primary pill pm-copy"
                :disabled="copying || resetting"
                @click="copyInvite"
              >
                <AtlasIcon :name="copied ? 'i-check' : 'i-link'" size="sm" />
                {{ copied ? t("projectMembers.copied") : t("projectMembers.copyLink") }}
              </button>
            </div>
          </div>
          <input
            v-if="manualLink"
            class="atlas-input pm-manual"
            :value="manualLink"
            readonly
            @focus="selectAll"
          />
        </div>
      </section>
    </div>

    <template #footer>
      <button
        v-if="me && !isOwner"
        type="button"
        class="atlas-btn atlas-btn-ghost pm-danger pm-leave"
        @click="openAction('leave', me)"
      >
        {{ t("projectMembers.leave") }}
      </button>
      <button type="button" class="atlas-btn atlas-btn-ghost" @click="$emit('close')">
        {{ t("common.close") }}
      </button>
    </template>
  </BaseDialog>
  <ProjectMemberActionDialog
    v-if="action"
    open
    :action="action"
    :project-id="projectId"
    :project-name="projectName"
    :member="actionMember"
    @close="action = null"
    @done="onActionDone"
  />
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasSelect from "@/components/common/AtlasSelect.vue";
import ProjectMemberActionDialog, {
  type MemberAction,
} from "@/components/ProjectMemberActionDialog.vue";
import { useProjectMembers } from "@/composables/useProjectMembers";
import { useToast } from "@/composables/useToast";
import { t, tEnum } from "@/i18n";
import { formatDate, formatDateTime } from "@/lib/formatTime";
import { publicName } from "@/lib/publicName";
import type {
  ProjectJoinMode,
  ProjectMemberItem,
  ProjectRole,
  ProjectUserLabel,
} from "@/types/project";
import { copyPendingTextToClipboard } from "@/utils/clipboard";

const props = defineProps<{
  open: boolean;
  projectId: string | null;
  projectName: string;
}>();

/** ``changed``：所有权变化；``left``：本人已退出，列表应移除该项目。 */
const emit = defineEmits<{ close: []; changed: []; left: [] }>();
const toast = useToast();

const {
  members,
  myRole,
  inviteSettings,
  joinRequests,
  clearProjectState,
  loadMembers,
  loadInviteSettings,
  updateJoinMode,
  issueInviteLink,
  resetInviteLink,
  loadJoinRequests,
  decideJoinRequest,
} = useProjectMembers();

const loading = ref(false);
const error = ref("");
const copying = ref(false);
const resetting = ref(false);
const copied = ref(false);
/** 剪贴板不可用时把链接显示出来手动复制。 */
const manualLink = ref("");
const deciding = ref("");
let reloadSeq = 0;
const joinMode = computed<ProjectJoinMode>(() => inviteSettings.value?.join_mode ?? "direct");
const joinModeOptions = computed(() =>
  (["approval", "direct"] as const).map((mode) => ({
    value: mode,
    label: tEnum("enums.projectJoinMode", mode),
  })),
);
let copiedTimer: ReturnType<typeof setTimeout> | null = null;

const notice = ref("");
const action = ref<MemberAction | null>(null);
const actionMember = ref<ProjectMemberItem | null>(null);

const isOwner = computed(() => myRole.value === "owner");
const me = computed(() => members.value.find((item) => item.is_me) ?? null);

/** 成员行的"更多"菜单挂到 body：列表与弹窗内容区都会裁切溢出。 */
const menu = ref<{ member: ProjectMemberItem; style: Record<string, string> } | null>(null);
const menuRef = ref<HTMLElement | null>(null);

function toggleMenu(member: ProjectMemberItem, event: MouseEvent) {
  if (menu.value?.member.user_id === member.user_id) {
    closeMenu();
    return;
  }
  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
  const openUp = window.innerHeight - rect.bottom < 110;
  menu.value = {
    member,
    style: {
      right: `${window.innerWidth - rect.right}px`,
      ...(openUp
        ? { bottom: `${window.innerHeight - rect.top + 4}px` }
        : { top: `${rect.bottom + 4}px` }),
    },
  };
  document.addEventListener("pointerdown", onOutsidePointer, true);
  document.addEventListener("keydown", onMenuKey);
  window.addEventListener("scroll", closeMenu, true);
  window.addEventListener("resize", closeMenu);
}

function closeMenu() {
  menu.value = null;
  document.removeEventListener("pointerdown", onOutsidePointer, true);
  document.removeEventListener("keydown", onMenuKey);
  window.removeEventListener("scroll", closeMenu, true);
  window.removeEventListener("resize", closeMenu);
}

function onOutsidePointer(event: PointerEvent) {
  const target = event.target as HTMLElement | null;
  if (menuRef.value?.contains(target) || target?.closest(".pm-more-btn")) return;
  closeMenu();
}

function onMenuKey(event: KeyboardEvent) {
  if (event.key === "Escape") closeMenu();
}

function pickAction(kind: MemberAction) {
  const member = menu.value?.member;
  closeMenu();
  if (member) openAction(kind, member);
}

onBeforeUnmount(closeMenu);

function openAction(kind: MemberAction, member: ProjectMemberItem) {
  notice.value = "";
  actionMember.value = member;
  action.value = kind;
}

async function onActionDone(kind: MemberAction, cleanupFailed: boolean) {
  const retry = cleanupFailed ? ` ${t("projectMembers.cleanupRetry")}` : "";
  if (kind === "leave") {
    emit("left");
    emit("close");
    return;
  }
  if (kind === "transfer" || kind === "remove") emit("changed");
  if (props.projectId) await reload(props.projectId);
  notice.value =
    kind === "transfer" ? t("projectMembers.transferred") : t("projectMembers.removed") + retry;
}

function initial(member: ProjectUserLabel): string {
  return publicName(member.nickname).slice(0, 1).toUpperCase();
}

function roleLabel(role: ProjectRole): string {
  return tEnum("enums.projectRole", role);
}

function describe(exc: unknown, fallback: string): string {
  return exc instanceof Error ? exc.message : fallback;
}

async function reload(projectId: string) {
  const seq = ++reloadSeq;
  loading.value = true;
  error.value = "";
  notice.value = "";
  resetCopyState();
  inviteSettings.value = null;
  joinRequests.value = [];
  try {
    await loadMembers(projectId);
    if (seq !== reloadSeq) return;
    if (myRole.value === "owner") {
      await Promise.all([loadInviteSettings(projectId), loadJoinRequests(projectId)]);
    } else {
      inviteSettings.value = null;
      joinRequests.value = [];
    }
  } catch (exc) {
    if (seq !== reloadSeq) return;
    error.value = describe(exc, t("projectMembers.loadFailed"));
  } finally {
    if (seq === reloadSeq) loading.value = false;
  }
}

function resetCopyState() {
  copied.value = false;
  manualLink.value = "";
  if (copiedTimer) clearTimeout(copiedTimer);
  copiedTimer = null;
}

async function resetInvite() {
  if (!props.projectId || resetting.value) return;
  const seq = reloadSeq;
  const projectId = props.projectId;
  resetting.value = true;
  error.value = "";
  resetCopyState();
  try {
    await resetInviteLink(projectId);
    if (seq !== reloadSeq || props.projectId !== projectId) return;
    toast.success(t("projectMembers.resetToast"));
  } catch (exc) {
    if (seq !== reloadSeq || props.projectId !== projectId) return;
    error.value = describe(exc, t("projectMembers.resetFailed"));
    toast.danger(describe(exc, t("projectMembers.resetFailed")));
  } finally {
    resetting.value = false;
  }
}

async function copyInvite() {
  if (!props.projectId || copying.value) return;
  copying.value = true;
  error.value = "";
  resetCopyState();
  const issuing = issueInviteLink(props.projectId);
  const ok = await copyPendingTextToClipboard(issuing.then((link) => link.url));
  try {
    const link = await issuing;
    if (ok) {
      copied.value = true;
      copiedTimer = setTimeout(() => (copied.value = false), 2000);
      toast.success(t("projectMembers.copyToast"));
    } else {
      manualLink.value = link.url;
      toast.warning(t("projectMembers.copyManual"));
    }
  } catch (exc) {
    error.value = describe(exc, t("projectMembers.inviteFailed"));
    toast.danger(describe(exc, t("projectMembers.inviteFailed")));
  } finally {
    copying.value = false;
  }
}

async function changeJoinMode(value: string | null) {
  if (!props.projectId || (value !== "direct" && value !== "approval")) return;
  if (value === joinMode.value) return;
  error.value = "";
  try {
    await updateJoinMode(props.projectId, value);
  } catch (exc) {
    error.value = describe(exc, t("projectMembers.joinModeFailed"));
  }
}

async function decide(requestId: string, approve: boolean) {
  if (!props.projectId || deciding.value) return;
  deciding.value = requestId;
  error.value = "";
  try {
    await decideJoinRequest(props.projectId, requestId, approve);
    if (approve) emit("changed");
  } catch (exc) {
    error.value = describe(exc, t("projectMembers.decideFailed"));
    await loadJoinRequests(props.projectId).catch(() => undefined);
  } finally {
    deciding.value = "";
  }
}

function selectAll(event: FocusEvent) {
  (event.target as HTMLInputElement).select();
}

watch(
  () => [props.open, props.projectId] as const,
  ([open, projectId], prev) => {
    if (!open || !projectId) {
      reloadSeq += 1;
      loading.value = false;
      clearProjectState();
      closeMenu();
      return;
    }
    if (prev && prev[1] && prev[1] !== projectId) {
      clearProjectState();
    }
    void reload(projectId);
  },
  { immediate: true },
);
</script>

<style scoped>
.pm {
  display: grid;
  gap: 1.5rem;
}

.pm-section {
  display: grid;
  gap: 0.6rem;
}

.pm-head {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  min-height: 2rem;
}

.pm-head h4 {
  margin: 0;
  font-size: 0.9rem;
  font-weight: 600;
}

.pm-count {
  min-width: 1.35rem;
  padding: 0 0.4rem;
  border-radius: 999px;
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-muted);
  font-size: 0.72rem;
  line-height: 1.35rem;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.pm-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--atlas-border);
  border-radius: var(--atlas-radius-md);
  overflow: hidden;
}

.pm-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  padding: 0.65rem 0.85rem;
  font-size: 0.86rem;
  transition: background 0.12s;
}

.pm-row + .pm-row {
  border-top: 1px solid var(--atlas-border);
}

.pm-row:hover {
  background: var(--atlas-surface-hover);
}

.pm-avatar {
  flex: none;
  width: 2rem;
  height: 2rem;
  border-radius: 50%;
  display: grid;
  place-items: center;
}

.pm-avatar {
  font-size: 0.8rem;
  font-weight: 650;
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-muted);
}

.pm-avatar.owner {
  background: var(--atlas-accent-muted);
  color: var(--atlas-accent);
}

.pm-main {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 0.1rem;
}

.pm-name,
.pm-sub {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pm-name {
  color: var(--atlas-fg);
  font-weight: 500;
}

.pm-me,
.pm-ident {
  margin-left: 0.3rem;
  color: var(--atlas-fg-subtle);
  font-size: 0.75rem;
  font-weight: 400;
}

.pm-ident {
  font-family: var(--atlas-font-mono, monospace);
}

.pm-sub {
  color: var(--atlas-fg-subtle);
  font-size: 0.75rem;
  font-variant-numeric: tabular-nums;
}

.pm-badge {
  flex: none;
  padding: 0.12rem 0.5rem;
  border-radius: 999px;
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg-muted);
  font-size: 0.72rem;
}

.pm-badge.owner {
  background: var(--atlas-accent-muted);
  color: var(--atlas-accent);
}

.pm-more {
  flex: none;
  display: flex;
  justify-content: flex-end;
  width: 2rem;
}

.pm-more-btn {
  display: grid;
  place-items: center;
  width: 1.8rem;
  height: 1.8rem;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--atlas-fg-muted);
  cursor: pointer;
}

.pm-more-btn:hover,
.pm-more-btn.active {
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
}

.pm-menu {
  position: fixed;
  z-index: 1200;
  min-width: 180px;
  display: grid;
  gap: 2px;
  padding: 6px;
  border: 1px solid var(--menu-line, transparent);
  border-radius: 24px;
  background: var(--menu-bg, var(--bg, var(--atlas-surface)));
  box-shadow:
    0 2px 8px rgba(0, 0, 0, 0.06),
    0 14px 28px rgba(0, 0, 0, 0.08);
  transform-origin: top right;
  animation: pm-menu-in 150ms cubic-bezier(0.25, 0.46, 0.45, 0.94);
}

@keyframes pm-menu-in {
  from { opacity: 0; transform: translateY(-4px) scale(0.9); }
  to { opacity: 1; transform: none; }
}

@media (prefers-reduced-motion: reduce) {
  .pm-menu { animation: none; }
}

.pm-menu-item {
  min-height: 36px;
  padding: 6px 10px;
  border: 0;
  border-radius: 16px;
  background: transparent;
  color: var(--ink, var(--atlas-fg));
  font: inherit;
  font-size: 14px;
  text-align: left;
  cursor: pointer;
}

.pm-menu-item:hover {
  background: var(--menu-hover, var(--surface-2, var(--atlas-bg-muted)));
}

.pm-menu-item:active {
  transform: scale(0.98);
}

.pm-menu-item.danger,
.pm-menu-item.danger:hover {
  color: #dc2626;
}

.pm-actions {
  flex: none;
  display: flex;
  justify-content: flex-end;
  gap: 0.15rem;
  min-width: 6.5rem;
}

.pm-action {
  padding: 0.3rem 0.55rem;
  border: 0;
  border-radius: var(--atlas-radius-sm);
  background: transparent;
  color: var(--atlas-fg-muted);
  font-size: 0.8rem;
  cursor: pointer;
}

.pm-action:hover {
  background: var(--atlas-bg-muted);
  color: var(--atlas-fg);
}

.pm-action.danger:hover {
  background: color-mix(in srgb, var(--atlas-danger) 10%, transparent);
  color: var(--atlas-danger);
}

.pm-invite {
  display: grid;
  gap: 0.6rem;
}

.pm-invite-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
}

.pm-invite-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.pm-copy,
.pm-reset {
  flex: none;
  white-space: nowrap;
}

.pm-invite-label {
  min-width: 0;
  color: var(--atlas-fg-muted);
  font-size: 0.82rem;
  line-height: 1.4;
}

.pm-invite-ttl {
  color: var(--atlas-fg-subtle);
}

.pm-join-mode {
  width: 8.5rem;
}

.pm-join-mode :deep(.atlas-select-trigger) {
  box-sizing: border-box;
  height: 32px;
  min-height: 32px;
  padding-block: 0;
  border-radius: var(--atlas-radius-sm);
}

.pm-manual {
  font-size: 0.8rem;
}

.pm-action.accent {
  color: var(--atlas-accent);
}

.pm-action.accent:hover {
  background: var(--atlas-accent-muted);
  color: var(--atlas-accent);
}

.pm-action:disabled {
  opacity: 0.5;
  cursor: default;
}

.pm-notice {
  margin: 0;
  color: var(--atlas-fg-muted);
  font-size: 0.8rem;
}

.pm-leave {
  margin: 0 auto 0 0;
}

.pm-danger {
  color: var(--atlas-danger);
}

.pm-error {
  margin: 0;
  color: var(--atlas-danger);
  font-size: 0.85rem;
}
</style>
