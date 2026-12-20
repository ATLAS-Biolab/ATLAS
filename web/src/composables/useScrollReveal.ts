import { onMounted, onUnmounted, ref } from "vue";

/**
 * 为 root 内每个 `[data-reveal]` 元素在进入视口时加 `.is-in`。
 * 支持 `animation-timeline: view()` 的浏览器由 CSS 直接按滚动驱动，本函数只作回退。
 */
export function useScrollReveal() {
  const rootRef = ref<HTMLElement | null>(null);
  let observer: IntersectionObserver | null = null;

  onMounted(() => {
    const root = rootRef.value;
    if (!root) return;
    const nodes = [...root.querySelectorAll<HTMLElement>("[data-reveal]")];
    if (!nodes.length) return;
    if (
      typeof IntersectionObserver === "undefined" ||
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      for (const node of nodes) node.classList.add("is-in");
      return;
    }
    observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          entry.target.classList.add("is-in");
          observer?.unobserve(entry.target);
        }
      },
      { root: null, threshold: 0, rootMargin: "0px 0px -22% 0px" },
    );
    for (const node of nodes) observer.observe(node);
  });

  onUnmounted(() => {
    observer?.disconnect();
    observer = null;
  });

  return { rootRef };
}
