import type { ResourceKind } from "@/composables/useResourceCatalog";

/** 与侧栏 / 工作区 / 资源中心同一套 AtlasIcon，按资源类型取值。 */
const KIND_ICONS: Record<ResourceKind, string> = {
  workspace_path: "i-drive",
  skill: "i-skill",
  agent_profile: "i-bot",
  team_profile: "i-users",
  mcp_server: "i-mcp",
  database: "i-db",
  http_api: "i-globe",
  plugin: "i-mcp",
  cloud_service: "i-globe",
  software_package: "i-cpu",
  compute_host: "i-compute-host",
};

export function resourceKindIcon(kind: ResourceKind | string | undefined): string {
  if (kind && kind in KIND_ICONS) return KIND_ICONS[kind as ResourceKind];
  if (kind === "agent_profile") return "i-bot";
  return "i-layers";
}
