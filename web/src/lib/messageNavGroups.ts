export const NAV_GROUP_SIZE = 20;

export interface ChatMessageNavItem {
  id: string;
  index: number;
  preview: string;
  /** Longer snippet for the rail hover peek and group popover. */
  detail?: string;
  /** ISO timestamp of the user message, shown inside collapsed 20-turn popovers. */
  createdAt?: string;
}

export interface NavRailGroupEntry {
  kind: "group";
  id: string;
  groupIndex: number;
  startIndex: number;
  endIndex: number;
  items: ChatMessageNavItem[];
  active: boolean;
}

export interface NavRailSingleEntry {
  kind: "single";
  id: string;
  item: ChatMessageNavItem;
  active: boolean;
}

export type NavRailEntry = NavRailGroupEntry | NavRailSingleEntry;

/**
 * 每满 `groupSize`（默认 20）条消息收拢为一颗圆点分组，
 * 末尾不足一整组的剩余消息继续以独立短横线展示。
 */
export function buildNavRailEntries(
  items: ChatMessageNavItem[],
  activeId: string | null,
  groupSize = NAV_GROUP_SIZE,
): NavRailEntry[] {
  const size = Math.max(1, Math.floor(groupSize));
  const fullGroups = Math.floor(items.length / size);
  const entries: NavRailEntry[] = [];

  for (let g = 0; g < fullGroups; g += 1) {
    const start = g * size;
    const chunk = items.slice(start, start + size);
    entries.push({
      kind: "group",
      id: `group-${g + 1}`,
      groupIndex: g + 1,
      startIndex: chunk[0].index,
      endIndex: chunk[chunk.length - 1].index,
      items: chunk,
      active: activeId !== null && chunk.some((item) => item.id === activeId),
    });
  }

  for (let i = fullGroups * size; i < items.length; i += 1) {
    const item = items[i];
    entries.push({
      kind: "single",
      id: item.id,
      item,
      active: activeId !== null && item.id === activeId,
    });
  }

  return entries;
}

/** 分组弹出列表里单行展示文案：优先用更完整的 detail 并压缩换行为单行，由 CSS 负责省略号截断。 */
export function formatNavGroupRowText(item: ChatMessageNavItem): string {
  const raw = (item.detail || item.preview || "").replace(/\s+/g, " ").trim();
  return raw || item.preview;
}
