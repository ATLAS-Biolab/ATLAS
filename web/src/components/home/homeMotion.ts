import type { Directive } from "vue";

type Cleanup = () => void;

const cleanups = new WeakMap<HTMLElement, Cleanup>();

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}

function bind(el: HTMLElement, move: (e: PointerEvent) => void, leave: () => void) {
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerleave", leave);
  cleanups.set(el, () => {
    el.removeEventListener("pointermove", move);
    el.removeEventListener("pointerleave", leave);
  });
}

function unbind(el: HTMLElement) {
  cleanups.get(el)?.();
  cleanups.delete(el);
}

/** 按指针位置写入 --rx/--ry（倾斜角）与 --mx/--my（高光中心）；值为最大倾角，0 仅跟随高光。 */
export const vTilt: Directive<HTMLElement, number | undefined> = {
  mounted(el, binding) {
    const max = binding.value ?? 8;
    el.classList.add("tilt");
    bind(
      el,
      (event) => {
        if (prefersReducedMotion()) return;
        const box = el.getBoundingClientRect();
        const x = (event.clientX - box.left) / box.width;
        const y = (event.clientY - box.top) / box.height;
        el.style.setProperty("--rx", `${((0.5 - y) * max).toFixed(2)}deg`);
        el.style.setProperty("--ry", `${((x - 0.5) * max).toFixed(2)}deg`);
        el.style.setProperty("--mx", `${(x * 100).toFixed(1)}%`);
        el.style.setProperty("--my", `${(y * 100).toFixed(1)}%`);
        el.classList.add("is-tilting");
      },
      () => {
        el.style.setProperty("--rx", "0deg");
        el.style.setProperty("--ry", "0deg");
        el.classList.remove("is-tilting");
      },
    );
  },
  unmounted: unbind,
};

export const vMagnetic: Directive<HTMLElement, number | undefined> = {
  mounted(el, binding) {
    const pull = binding.value ?? 0.28;
    el.classList.add("magnetic");
    bind(
      el,
      (event) => {
        if (prefersReducedMotion()) return;
        const box = el.getBoundingClientRect();
        const dx = event.clientX - (box.left + box.width / 2);
        const dy = event.clientY - (box.top + box.height / 2);
        el.style.setProperty("--tx", `${(dx * pull).toFixed(1)}px`);
        el.style.setProperty("--ty", `${(dy * pull).toFixed(1)}px`);
      },
      () => {
        el.style.setProperty("--tx", "0px");
        el.style.setProperty("--ty", "0px");
      },
    );
  },
  unmounted: unbind,
};
