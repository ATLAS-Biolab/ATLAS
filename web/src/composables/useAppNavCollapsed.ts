import { ref, watch } from "vue";

export const APP_NAV_COLLAPSED_KEY = "atlas.app.nav.collapsed";

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(APP_NAV_COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

const collapsed = ref(readCollapsed());

let persistWatchInstalled = false;
function ensurePersistWatch() {
  if (persistWatchInstalled) return;
  persistWatchInstalled = true;
  watch(collapsed, (value) => {
    try {
      localStorage.setItem(APP_NAV_COLLAPSED_KEY, value ? "1" : "0");
    } catch {
      /* ignore */
    }
  });
}

/** 门户最左侧导航：折叠为仅图标轨，状态跨页面持久化。 */
export function useAppNavCollapsed() {
  ensurePersistWatch();

  function setCollapsed(next: boolean) {
    collapsed.value = next;
  }

  function toggleCollapsed() {
    collapsed.value = !collapsed.value;
  }

  return { collapsed, setCollapsed, toggleCollapsed };
}
