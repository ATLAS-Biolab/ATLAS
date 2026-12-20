import { ref, watch } from "vue";

const STORAGE_KEY = "atlas.workspace.layout.v1";

interface PersistedWorkspaceLayout {
  rightRailVisible?: boolean;
  leftWidth?: number;
  rightWidth?: number;
  /** Bench left rail: workspace share vs compute (0–1). */
  leftSplitRatio?: number;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function readStoredLayout(): PersistedWorkspaceLayout {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}") as PersistedWorkspaceLayout;
  } catch {
    return {};
  }
}

const DEFAULT_LEFT_SPLIT = 0.58;
const LEFT_SPLIT_MIN = 0.15;
const LEFT_SPLIT_MAX = 0.85;

const stored = readStoredLayout();

// Module-level singletons so bench shell instances share one persisted layout state.
const rightRailVisible = ref(stored.rightRailVisible ?? true);
const leftWidth = ref(clamp(stored.leftWidth ?? 300, 240, 520));
/** Chat rail — higher max so wide chat_ui tables / reports fit. */
const rightWidth = ref(clamp(stored.rightWidth ?? 420, 280, 820));
const leftSplitRatio = ref(
  clamp(stored.leftSplitRatio ?? DEFAULT_LEFT_SPLIT, LEFT_SPLIT_MIN, LEFT_SPLIT_MAX),
);

let persistWatchInstalled = false;
function ensurePersistWatch() {
  if (persistWatchInstalled) return;
  persistWatchInstalled = true;
  watch([rightRailVisible, leftWidth, rightWidth, leftSplitRatio], () => {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        rightRailVisible: rightRailVisible.value,
        leftWidth: leftWidth.value,
        rightWidth: rightWidth.value,
        leftSplitRatio: leftSplitRatio.value,
      }),
    );
  });
}

export function useWorkspaceLayout() {
  ensurePersistWatch();

  function setLeftWidth(width: number) {
    leftWidth.value = clamp(width, 240, 520);
  }

  function setRightWidth(width: number) {
    rightWidth.value = clamp(width, 280, 820);
  }

  function setLeftSplitRatio(ratio: number) {
    leftSplitRatio.value = clamp(ratio, LEFT_SPLIT_MIN, LEFT_SPLIT_MAX);
  }

  return {
    rightRailVisible,
    leftWidth,
    rightWidth,
    leftSplitRatio,
    setLeftWidth,
    setRightWidth,
    setLeftSplitRatio,
  };
}
