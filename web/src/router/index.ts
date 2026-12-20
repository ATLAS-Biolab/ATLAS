import { createRouter, createWebHistory } from "vue-router";
import { resumeBrowserSession } from "@/composables/useAuth";
import { isPublicAuthPath, normalizeRoutePath } from "@/lib/publicPaths";
import { safeNextPath } from "@/lib/sessionAuth";
import { useAuthStore } from "@/stores/auth";

export const DEFAULT_APP_PATH = "/projects";

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: "/",
      component: () => import("@/views/HomeView.vue"),
      meta: { title: "portal.routes.home" },
    },
    {
      path: "/login",
      component: () => import("@/views/LoginView.vue"),
      meta: { title: "portal.routes.login" },
    },
    {
      path: "/",
      component: () => import("@/components/layout/AppShell.vue"),
      children: [
        {
          path: "projects",
          component: () => import("@/views/ProjectsView.vue"),
          meta: { page: "projects", title: "portal.routes.projects" },
        },
        {
          path: "invite/:token",
          component: () => import("@/views/ProjectInviteView.vue"),
          meta: { page: "projects", title: "portal.routes.projectInvite" },
        },
        {
          path: "snapshots/:id",
          component: () => import("@/views/SnapshotView.vue"),
          meta: { page: "snapshots", title: "portal.routes.snapshot" },
        },
        {
          path: "assistant",
          component: () => import("@/views/AssistantView.vue"),
          meta: { page: "assistant", title: "portal.routes.assistant" },
        },
        {
          path: "files",
          component: () => import("@/views/FilesView.vue"),
          meta: { page: "files", title: "portal.routes.files" },
        },
        {
          path: "skills",
          component: () => import("@/views/SkillsView.vue"),
          meta: { page: "skills", title: "portal.routes.skills" },
        },
        {
          path: "skills/:id",
          component: () => import("@/views/SkillDetailView.vue"),
          meta: { page: "skills", title: "portal.routes.skillDetail" },
        },
        { path: "databases", redirect: "/resource" },
        {
          path: "resource",
          component: () => import("@/views/ResourcesView.vue"),
          meta: { page: "resource", title: "portal.routes.resource" },
        },
        {
          path: "plugin-services",
          component: () => import("@/views/PluginServicesView.vue"),
          meta: { page: "pluginServices", title: "portal.routes.pluginServices" },
        },
        {
          path: "models",
          component: () => import("@/views/ModelsView.vue"),
          meta: { page: "models", title: "portal.routes.models" },
        },
        {
          path: "compute-hosts",
          component: () => import("@/views/ComputeHostsView.vue"),
          meta: { page: "computeHosts", title: "portal.routes.computeHosts" },
        },
      ],
    },
    // 公开快照链接：持链接即可查看，不经登录守卫与 AppShell。
    {
      path: "/s/:token",
      component: () => import("@/views/SnapshotShareView.vue"),
      meta: { public: true, page: "snapshots", title: "portal.routes.snapshot" },
    },
    {
      path: "/agent",
      component: () => import("@/views/ChatView.vue"),
      meta: { page: "agent", title: "portal.routes.agent" },
    },
    { path: "/chat", redirect: "/agent" },
    {
      path: "/admin",
      component: () => import("@/components/layout/AdminShell.vue"),
      meta: { requiresAdmin: true },
      children: [
        {
          path: "",
          component: () => import("@/views/admin/AdminOverviewView.vue"),
          meta: { title: "admin.routes.overview", ownPageHead: true },
        },
        {
          path: "users",
          component: () => import("@/views/admin/AdminUsersView.vue"),
          meta: { title: "admin.routes.users", ownPageHead: true },
        },
        {
          path: "models",
          component: () => import("@/views/AdminModelsView.vue"),
          meta: { title: "admin.routes.models" },
        },
        {
          path: "agents",
          component: () => import("@/views/admin/AdminAgentsView.vue"),
          meta: { title: "admin.routes.agents", ownPageHead: true },
        },
        {
          path: "agent-policy",
          component: () => import("@/views/admin/AdminAgentPolicyView.vue"),
          meta: { title: "admin.routes.agentPolicy", ownPageHead: true },
        },
        {
          path: "skills",
          component: () => import("@/views/admin/AdminSkillsView.vue"),
          meta: { title: "admin.routes.skills", ownPageHead: true },
        },
        {
          path: "integrations",
          component: () => import("@/views/admin/AdminIntegrationsView.vue"),
          meta: { title: "admin.routes.integrations", ownPageHead: true },
        },
        {
          path: "notifications",
          component: () => import("@/views/admin/AdminNotificationsView.vue"),
          meta: { title: "admin.routes.notifications", ownPageHead: true },
        },
        {
          path: "usage",
          component: () => import("@/views/admin/AdminUsageView.vue"),
          meta: { title: "admin.routes.usage", ownPageHead: true },
        },
        {
          path: "monitoring",
          component: () => import("@/views/admin/AdminMonitoringView.vue"),
          meta: { title: "admin.routes.monitoring" },
        },
        {
          path: "ops",
          component: () => import("@/views/admin/AdminOpsView.vue"),
          meta: { title: "admin.routes.ops", ownPageHead: true },
        },
      ],
    },
  ],
});

let authBootstrap: Promise<void> | null = null;
router.beforeEach(async (to) => {
  authBootstrap ??= resumeBrowserSession();
  await authBootstrap;
  const auth = useAuthStore();
  if (to.meta.public) return true;
  const path = normalizeRoutePath(to.path);
  if (isPublicAuthPath(path)) {
    if (path === "/login" && auth.authSessionId) {
      return safeNextPath(to.query.next) || DEFAULT_APP_PATH;
    }
    return true;
  }
  if (!auth.authSessionId) {
    const next = safeNextPath(to.fullPath);
    return next ? { path: "/login", query: { next } } : { path: "/login" };
  }
  if (!to.matched.some((record) => record.meta.requiresAdmin)) return true;
  if (!auth.isAdmin) return { path: DEFAULT_APP_PATH };
  return true;
});

export default router;
