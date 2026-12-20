import { DATA_ROOT, SHARED_ROOT, virtualRootOf, WORKSPACE_ROOT } from "@/composables/workspacePath";
import { t } from "@/i18n";

/** 界面上的位置：虚拟根换成云盘 / 工作区 / 分享区，后面的文件夹名保留。 */
export function displayWorkspacePath(path: string): string {
  const normalized = String(path || "").replace(/\\/g, "/");
  const root = virtualRootOf(normalized);
  if (root !== DATA_ROOT && root !== WORKSPACE_ROOT && root !== SHARED_ROOT) return normalized;
  const label =
    root === DATA_ROOT
      ? t("files.personalData")
      : root === SHARED_ROOT
        ? t("files.pathShared")
        : t("files.myWorkspace");
  return `${label}${normalized.slice(root.length)}`;
}
