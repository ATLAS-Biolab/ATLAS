<template>
  <div class="user-avatar-menu" :class="[`variant-${variant}`, `mode-${mode}`]" @keydown.escape="closeMenu">
    <button
      v-if="variant === 'header'"
      ref="triggerRef"
      type="button"
      class="avatar"
      :title="username"
      aria-haspopup="menu"
      :aria-expanded="open"
      @pointerdown.stop
      @click.stop="toggle"
    >
      <img v-if="avatarUrl" :src="avatarUrl" alt="" class="avatar-img" />
      <template v-else>{{ initial }}</template>
    </button>

    <div v-else class="userbox-row" :class="{ collapsed }">
      <button
        ref="triggerRef"
        type="button"
        class="userbox"
        aria-haspopup="menu"
        :aria-expanded="open"
        :title="collapsed ? username : undefined"
        @pointerdown.stop
        @click.stop="toggle"
      >
        <div class="avatar userbox-avatar">
          <img v-if="avatarUrl" :src="avatarUrl" alt="" class="avatar-img" />
          <template v-else>{{ initial }}</template>
        </div>
        <div v-if="!collapsed" class="col grow">
          <div class="userbox-name">{{ username }}</div>
          <div v-if="mode === 'admin'" class="userbox-plan">{{ subtitle }}</div>
        </div>
      </button>
      <!-- 侧栏尾部行内插槽：通知铃铛等图标放在用户块与折叠按钮之间 -->
      <slot />
      <button
        v-if="collapsible"
        type="button"
        class="nav-collapse-btn"
        :title="collapseLabel"
        :aria-label="collapseLabel"
        :aria-expanded="!collapsed"
        @pointerdown.stop
        @click.stop="emit('toggle-collapse')"
      >
        <AtlasIcon name="i-panel-right" size="sm" />
      </button>
    </div>

    <Teleport to="body">
      <div
        v-if="open"
        ref="menuRef"
        class="floating-menu avatar-menu atlas-menu"
        role="menu"
        :style="menuStyle"
        @pointerdown.stop
        @click.stop
      >
        <template v-if="mode === 'admin'">
          <button type="button" role="menuitem" @click="goApp">
            {{ t("admin.shell.gotoApp") }}
          </button>
          <button type="button" role="menuitem" class="is-danger" @click="onLogout">
            {{ t("admin.shell.logout") }}
          </button>
        </template>
        <template v-else>
          <button v-if="auth.isAdmin" type="button" role="menuitem" @click="goAdmin">
            {{ t("common.adminConsole") }}
          </button>
          <button type="button" role="menuitem" @click="openSettings">{{ t("common.settings") }}</button>
          <button type="button" role="menuitem" class="is-danger" @click="onLogout">{{ t("common.logout") }}</button>
        </template>
      </div>
    </Teleport>

    <SettingsDialog v-if="mode !== 'admin'" :open="settingsOpen" @close="settingsOpen = false" />
    <LogoutConfirmDialog
      :open="logoutConfirmOpen"
      :busy="logoutBusy"
      @close="logoutConfirmOpen = false"
      @confirm="confirmLogout"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, type CSSProperties } from "vue";
import { useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import LogoutConfirmDialog from "@/components/LogoutConfirmDialog.vue";
import SettingsDialog from "@/components/SettingsDialog.vue";
import { t } from "@/i18n";
import { useAuth } from "@/composables/useAuth";
import { useAuthStore } from "@/stores/auth";

const props = withDefaults(
  defineProps<{
    variant?: "header" | "sidebar";
    /** app：门户/工作台菜单；admin：后台侧栏（进入应用 / 退出登录） */
    mode?: "app" | "admin";
    /** 是否显示侧栏折叠按钮（门户 AppSidebar） */
    collapsible?: boolean;
    /** 侧栏是否已折叠为仅图标 */
    collapsed?: boolean;
  }>(),
  { variant: "header", mode: "app", collapsible: false, collapsed: false },
);

const emit = defineEmits<{
  "toggle-collapse": [];
}>();

const auth = useAuthStore();
const { logout } = useAuth();
const router = useRouter();

const open = ref(false);
const settingsOpen = ref(false);
const logoutConfirmOpen = ref(false);
const logoutBusy = ref(false);
const triggerRef = ref<HTMLElement | null>(null);
const menuRef = ref<HTMLElement | null>(null);
const menuPos = ref({ top: 0, left: 0, width: 192, maxHeight: 320 });

const username = computed(() => auth.displayName);
const initial = computed(() => username.value.trim().slice(0, 1).toUpperCase() || "U");
const avatarUrl = computed(() => auth.avatarUrl || "");
const subtitle = computed(() =>
  props.mode === "admin"
    ? auth.role || t("admin.shell.title")
    : t("portal.account.subtitle"),
);
const collapseLabel = computed(() =>
  props.collapsed ? t("portal.account.expandNav") : t("portal.account.collapseNav"),
);

const menuStyle = computed<CSSProperties>(() => ({
  position: "fixed",
  top: `${menuPos.value.top}px`,
  left: `${menuPos.value.left}px`,
  width: `${menuPos.value.width}px`,
  maxHeight: `${menuPos.value.maxHeight}px`,
  zIndex: 1200,
}));

function updatePosition() {
  const trigger = triggerRef.value;
  if (!trigger) return;
  const rect = trigger.getBoundingClientRect();
  const width = 192;
  const gap = 6;
  const menuEl = menuRef.value;
  const measured = menuEl?.getBoundingClientRect().height ?? 0;
  const menuHeight = measured > 0 ? measured : 148;
  const maxHeight = Math.min(320, window.innerHeight - 16);
  const left = Math.min(
    Math.max(8, rect.left),
    window.innerWidth - width - 8,
  );
  let top: number;
  if (props.variant === "sidebar") {
    // 侧栏底部：贴着触发条向上展开
    top = Math.max(8, rect.top - menuHeight - gap);
  } else {
    top = rect.bottom + gap;
    if (top + menuHeight > window.innerHeight - 8) {
      top = Math.max(8, rect.top - menuHeight - gap);
    }
  }
  menuPos.value = { top, left, width, maxHeight };
}

function addListeners() {
  window.addEventListener("pointerdown", onOutside, true);
  window.addEventListener("resize", updatePosition);
  window.addEventListener("scroll", updatePosition, true);
}

function removeListeners() {
  window.removeEventListener("pointerdown", onOutside, true);
  window.removeEventListener("resize", updatePosition);
  window.removeEventListener("scroll", updatePosition, true);
}

function onOutside(event: Event) {
  const target = event.target as Node | null;
  if (!target) return;
  if (triggerRef.value?.contains(target)) return;
  const menu = document.querySelector(".avatar-menu");
  if (menu?.contains(target)) return;
  closeMenu();
}

async function toggle() {
  open.value = !open.value;
  if (open.value) {
    await nextTick();
    updatePosition();
    // 再测一次真实高度，避免首帧估算偏大导致空隙
    requestAnimationFrame(() => updatePosition());
    addListeners();
  } else {
    removeListeners();
  }
}

function closeMenu() {
  if (!open.value) return;
  open.value = false;
  removeListeners();
}

function openSettings() {
  closeMenu();
  settingsOpen.value = true;
}

function goAdmin() {
  closeMenu();
  void router.push("/admin");
}

function goApp() {
  closeMenu();
  void router.push("/projects");
}

function onLogout() {
  closeMenu();
  logoutConfirmOpen.value = true;
}

async function confirmLogout() {
  if (logoutBusy.value) return;
  logoutBusy.value = true;
  try {
    await logout();
    logoutConfirmOpen.value = false;
    await router.push("/");
  } finally {
    logoutBusy.value = false;
  }
}

onBeforeUnmount(() => {
  removeListeners();
});
</script>

<style scoped>
.user-avatar-menu {
  display: inline-flex;
  align-items: center;
}

.variant-sidebar {
  display: block;
  width: 100%;
}

.avatar {
  appearance: none;
  padding: 0;
  cursor: pointer;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  flex: none;
  background: var(--ink, #1a1a1a);
  color: var(--bg, #fff);
  display: grid;
  place-items: center;
  font-weight: 600;
  font-size: 13px;
  border: 0;
  overflow: hidden;
}

[data-theme="dark"] .avatar {
  background: var(--surface-3);
  color: var(--ink);
  box-shadow: inset 0 0 0 1px var(--line-2);
}

.avatar-img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.userbox-row {
  display: flex;
  align-items: center;
  gap: 2px;
  width: 100%;
  min-width: 0;
}

.userbox-row.collapsed {
  flex-direction: column;
  gap: 4px;
}

.userbox {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 36px;
  padding: 0 6px 0 8px;
  border-radius: var(--r-sm, 8px);
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  color: inherit;
  font: inherit;
  transition: background 0.15s ease;
}

.userbox-row.collapsed .userbox {
  flex: none;
  justify-content: center;
  padding: 0;
  width: 36px;
  height: 36px;
  border-radius: 999px;
}

.userbox:hover {
  background: var(--surface-2, #f0f1f3);
}

.userbox-avatar {
  width: 28px;
  height: 28px;
  font-size: 12px;
}

.col.grow {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 0;
}

.userbox-name {
  font-size: 13px;
  font-weight: 600;
  line-height: 1.2;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.userbox-plan {
  font-size: 11px;
  color: var(--muted-2, #888);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-collapse-btn {
  appearance: none;
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted-2, #888);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.nav-collapse-btn:hover,
.nav-collapse-btn:active {
  background: var(--surface-2, #f0f1f3);
  color: var(--ink, #1a1a1a);
}

.userbox-row.collapsed .nav-collapse-btn {
  width: 28px;
  height: 28px;
}
</style>

<style>
.floating-menu.avatar-menu {
  display: flex;
  flex-direction: column;
  gap: 2px;
  overflow: auto;
}

.floating-menu.avatar-menu button {
  appearance: none;
  font: inherit;
}
</style>
