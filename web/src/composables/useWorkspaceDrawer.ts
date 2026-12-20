import { computed, ref, type CSSProperties } from "vue";

/** 工作空间抽屉开合时长；拖拽改宽不走这段过渡。 */
export const WORKSPACE_DRAWER_MS = 720;

export function workspaceDrawerDuration(): number {
  if (typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    return 0;
  }
  return WORKSPACE_DRAWER_MS;
}

export function workspaceDrawerStyle(
  width: number,
  chatMinWidth: number,
  options: { fullBleed: boolean; expanded: boolean },
): CSSProperties | undefined {
  if (options.fullBleed || options.expanded) return undefined;
  return {
    "--ws-drawer-w": `${width}px`,
    "--ws-chat-min": `${chatMinWidth}px`,
  } as CSSProperties;
}

/** 预览上限按主栏实宽扣聊天保底，不够时压缩预览下限而不是挤占聊天。 */
export function workspacePreviewBounds(
  paneWidth: number,
  options: { chatMin: number; previewMin: number; fullBleed: boolean },
): { min: number; max: number } {
  const pane = Math.max(0, paneWidth);
  if (options.fullBleed) return { min: pane, max: pane };
  const max = Math.max(0, pane - options.chatMin);
  const min = Math.min(Math.max(0, options.previewMin), max);
  return { min, max };
}

/** 右侧工作空间抽屉：v-if 在 leave 期间仍由 Vue Transition 挂着，预览内容要等 after-leave 再清。 */
export function useWorkspaceDrawer() {
  const open = ref(false);
  const leaving = ref(false);

  const present = computed(() => open.value || leaving.value);

  function openDrawer() {
    leaving.value = false;
    open.value = true;
  }

  function closeDrawer(): "closed" | "closing" {
    if (!open.value && !leaving.value) return "closed";
    leaving.value = true;
    open.value = false;
    return "closing";
  }

  function afterLeave() {
    leaving.value = false;
  }

  return { open, leaving, present, openDrawer, closeDrawer, afterLeave };
}
