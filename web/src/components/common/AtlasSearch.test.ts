import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import AtlasSearch from "./AtlasSearch.vue";

let app: ReturnType<typeof createApp> | undefined;
let root: HTMLDivElement;

afterEach(() => {
  app?.unmount();
  root?.remove();
  __resetLocaleForTests();
});

async function mountSearch() {
  setLocalePreference("zh-CN");
  const value = ref("");
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    setup() {
      return () => h(AtlasSearch, {
        modelValue: value.value,
        "onUpdate:modelValue": (next: string) => {
          value.value = next;
        },
        placeholder: "搜索资源…",
      });
    },
  });
  app.mount(root);
  await nextTick();
  return root.querySelector("input") as HTMLInputElement;
}

describe("AtlasSearch IME placeholder", () => {
  it("hides the placeholder while a composition is in progress", async () => {
    const input = await mountSearch();
    const field = input.parentElement as HTMLElement;
    expect(field.classList.contains("is-composing")).toBe(false);
    expect(field.querySelector(".t-clear-placeholder")?.textContent).toBe("搜索资源…");

    input.dispatchEvent(new CompositionEvent("compositionstart"));
    await nextTick();
    expect(field.classList.contains("is-composing")).toBe(true);

    input.value = "rd";
    input.dispatchEvent(new CompositionEvent("compositionend"));
    await nextTick();
    await nextTick();
    expect(field.classList.contains("is-composing")).toBe(false);
  });
});
