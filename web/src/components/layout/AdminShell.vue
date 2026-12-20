<template>
  <div class="admin-shell">
    <aside class="admin-nav">
      <div class="brand">
        <AtlasLogo size="sm" />
        <span>{{ t("admin.shell.title") }}</span>
      </div>
      <nav>
        <RouterLink
          v-for="item in nav"
          :key="item.to"
          :to="item.to"
          class="nav-item"
          :class="{ active: isActive(item.to) }"
        >
          {{ t(item.labelKey) }}
        </RouterLink>
      </nav>
      <div class="nav-foot">
        <UserAvatarMenu variant="sidebar" mode="admin" />
      </div>
    </aside>
    <main class="admin-main">
      <section class="admin-body">
        <header v-if="showShellPageHead" class="page-head">
          <h1 class="page-title">{{ title }}</h1>
          <p v-if="subtitle" class="page-sub">{{ subtitle }}</p>
        </header>
        <div class="admin-view" :class="{ 'has-shell-head': showShellPageHead }">
          <RouterView />
        </div>
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import AtlasLogo from "@/components/AtlasLogo.vue";
import UserAvatarMenu from "@/components/UserAvatarMenu.vue";
import { useAuthStore } from "@/stores/auth";
import { t } from "@/i18n";

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

const nav = [
  { to: "/admin", labelKey: "admin.routes.overview" },
  { to: "/admin/users", labelKey: "admin.routes.users" },
  { to: "/admin/models", labelKey: "admin.routes.models" },
  { to: "/admin/agents", labelKey: "admin.routes.agents" },
  { to: "/admin/agent-policy", labelKey: "admin.routes.agentPolicy" },
  { to: "/admin/skills", labelKey: "admin.routes.skills" },
  { to: "/admin/integrations", labelKey: "admin.routes.integrations" },
  { to: "/admin/notifications", labelKey: "admin.routes.notifications" },
  { to: "/admin/usage", labelKey: "admin.routes.usage" },
  { to: "/admin/monitoring", labelKey: "admin.routes.monitoring" },
  { to: "/admin/ops", labelKey: "admin.routes.ops" },
];

const title = computed(() => {
  const key = route.meta.title as string | undefined;
  return key ? t(key) : t("admin.shell.title");
});

const subtitle = computed(() => {
  const key = route.meta.subtitle as string | undefined;
  return key ? t(key) : "";
});

/** 页面自带 page-head（如智能体）时不再由壳层渲染标题 */
const showShellPageHead = computed(() => route.meta.ownPageHead !== true);

function isActive(path: string) {
  if (path === "/admin") return route.path === "/admin";
  return route.path === path || route.path.startsWith(`${path}/`);
}

onMounted(() => {
  if (!auth.authSessionId) {
    void router.replace("/");
    return;
  }
  if (!auth.isAdmin) {
    void router.replace("/projects");
  }
});
</script>

<style scoped>
.admin-shell {
  display: grid;
  grid-template-columns: 15rem 1fr;
  height: 100%;
  max-height: 100%;
  overflow: hidden;
  background: var(--bg-soft, #f4f5f7);
  color: var(--ink, #1a1a1a);
}
.admin-nav {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1rem 0.75rem;
  border-right: 1px solid var(--overlay-line, var(--line, #e5e7eb));
  background: var(--overlay-bg, var(--surface, #fff));
  min-height: 0;
  overflow: hidden;
}
.brand {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.35rem 0.5rem 0.75rem;
  font-weight: 650;
  font-size: 0.95rem;
  flex-shrink: 0;
}
nav {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  flex: 1;
  min-height: 0;
  overflow: auto;
}
.nav-item {
  padding: 0.45rem 0.65rem;
  border-radius: 0.45rem;
  color: var(--ink-2, #444);
  text-decoration: none;
  font-size: 0.875rem;
}
.nav-item:hover {
  background: var(--overlay-hover, #f0f1f3);
}
.nav-item.active {
  background: var(--overlay-hover, #e8eef8);
  color: var(--ink, #111);
  font-weight: 600;
}
.nav-foot {
  padding-top: 0.5rem;
  border-top: 1px solid var(--line, #e5e7eb);
  flex-shrink: 0;
}
.admin-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  overflow: hidden;
}
.admin-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
/* padding 放在滚动层上，滚动条贴主内容区右缘，而不是被外层 padding 顶到内侧 */
.admin-view {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: auto;
  -webkit-overflow-scrolling: touch;
  padding: 1.25rem 1.5rem;
}
.admin-view > :deep(*) {
  width: 100%;
  box-sizing: border-box;
}
.admin-view.has-shell-head {
  padding-top: 0;
}
.page-head {
  flex: none;
  margin-bottom: 1.25rem;
  padding: 1.25rem 1.5rem 0;
}
.page-title {
  margin: 0;
  font-size: 1.35rem;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--ink, #111);
}
.page-sub {
  margin: 0.4rem 0 0;
  max-width: 48rem;
  font-size: 0.875rem;
  line-height: 1.5;
  color: var(--muted, #666);
}
/* 统一后台按钮为前台胶囊体系（36px 常规 / 28px 轻量行操作）。 */
.admin-shell :deep(.btn),
.admin-shell :deep(.export-btn) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 36px;
  padding: 0 16px;
  border-radius: var(--r-pill, 999px);
  border: 1px solid var(--line-2);
  background: var(--bg);
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
  white-space: nowrap;
  box-shadow: none;
  cursor: pointer;
  transition:
    background var(--dur-1) var(--ease),
    border-color var(--dur-1) var(--ease),
    color var(--dur-1) var(--ease),
    transform var(--dur-1) var(--ease);
}
.admin-shell :deep(.btn.sm),
.admin-shell :deep(.act-btn),
.admin-shell :deep(.secret-clear) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 28px;
  padding: 0 12px;
  border-radius: var(--r-pill, 999px);
  border: 1px solid transparent;
  background: var(--surface-2);
  font-size: 12.5px;
  font-weight: 500;
  color: var(--ink-2);
  white-space: nowrap;
  box-shadow: none;
  cursor: pointer;
  transition:
    background var(--dur-1) var(--ease),
    border-color var(--dur-1) var(--ease),
    color var(--dur-1) var(--ease),
    transform var(--dur-1) var(--ease);
}
.admin-shell :deep(.btn:hover:not(:disabled)),
.admin-shell :deep(.export-btn:hover:not(:disabled)) {
  background: var(--surface-2);
  border-color: var(--line-strong);
}
.admin-shell :deep(.btn.sm:hover:not(:disabled)),
.admin-shell :deep(.act-btn:hover:not(:disabled)),
.admin-shell :deep(.secret-clear:hover:not(:disabled)) {
  background: var(--surface-3);
  border-color: transparent;
  color: var(--ink);
}
.admin-shell :deep(.btn:active:not(:disabled)),
.admin-shell :deep(.act-btn:active:not(:disabled)) {
  transform: translateY(0.5px);
}
.admin-shell :deep(.btn:disabled),
.admin-shell :deep(.act-btn:disabled),
.admin-shell :deep(.secret-clear:disabled) {
  opacity: 0.48;
  cursor: not-allowed;
}
.admin-shell :deep(.btn.primary),
.admin-shell :deep(.create-btn) {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 36px;
  padding: 0 16px;
  border-radius: var(--r-pill, 999px);
  border: 1px solid var(--blue);
  background: var(--blue);
  color: #fff;
  font-size: 13px;
  font-weight: 550;
  box-shadow: none;
  cursor: pointer;
}
.admin-shell :deep(.btn.primary:hover:not(:disabled)),
.admin-shell :deep(.create-btn:hover:not(:disabled)) {
  background: var(--blue-press);
  border-color: var(--blue-press);
  opacity: 1;
}
.admin-shell :deep(.btn.ghost) {
  background: transparent;
  border-color: transparent;
  color: var(--ink-2);
}
.admin-shell :deep(.btn.ghost:hover:not(:disabled)) {
  background: var(--surface-2);
  border-color: transparent;
  color: var(--ink);
}
.admin-shell :deep(.btn.danger),
.admin-shell :deep(.act-btn.danger) {
  color: var(--err, #cf4034);
  background: var(--surface-2);
  border-color: transparent;
}
.admin-shell :deep(.btn.danger:hover:not(:disabled)),
.admin-shell :deep(.act-btn.danger:hover:not(:disabled)) {
  background: var(--err-soft);
  border-color: transparent;
  color: var(--err, #cf4034);
}
@media (max-width: 860px) {
  .admin-shell {
    grid-template-columns: 1fr;
    grid-template-rows: auto 1fr;
  }
  .admin-nav {
    border-right: none;
    border-bottom: 1px solid var(--line, #e5e7eb);
    overflow: visible;
  }
  nav {
    flex-direction: row;
    flex-wrap: wrap;
    overflow: visible;
  }
}
</style>
