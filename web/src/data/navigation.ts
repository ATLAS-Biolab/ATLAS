export interface NavItem {
  id: string;
  to: string;
  icon: string;
  /** i18n key；渲染方负责 t() 解析。 */
  labelKey: string;
  badge?: string;
}

export interface NavGroup {
  /** i18n key。 */
  groupKey: string;
  items: NavItem[];
}

// AppShell 侧栏导航分组。item.id 对齐路由 meta.page，用于高亮当前页。
export const NAV_GROUPS: NavGroup[] = [
  {
    groupKey: "portal.nav.groups.workspace",
    items: [
      { id: "projects", to: "/projects", icon: "i-folder", labelKey: "portal.nav.items.projects" },
      { id: "assistant", to: "/assistant", icon: "i-bot", labelKey: "portal.nav.items.assistant" },
      { id: "files", to: "/files", icon: "i-cloud-drive", labelKey: "portal.nav.items.files" },
    ],
  },
  {
    groupKey: "portal.nav.groups.capabilities",
    items: [
      { id: "skills", to: "/skills", icon: "i-skill", labelKey: "portal.nav.items.skills" },
      { id: "resource", to: "/resource", icon: "i-resource", labelKey: "portal.nav.items.resource" },
      { id: "pluginServices", to: "/plugin-services", icon: "i-mcp", labelKey: "portal.nav.items.pluginServices" },
    ],
  },
  {
    groupKey: "portal.nav.groups.config",
    items: [
      { id: "models", to: "/models", icon: "i-sliders", labelKey: "portal.nav.items.models" },
      {
        id: "computeHosts",
        to: "/compute-hosts",
        icon: "i-compute-host",
        labelKey: "portal.nav.items.computeHosts",
      },
    ],
  },
];
