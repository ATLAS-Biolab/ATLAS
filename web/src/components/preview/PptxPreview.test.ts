import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { t } from "@/i18n";
import PptxPreview from "./PptxPreview.vue";

vi.mock("@vue-office/pptx", () => ({
  default: {
    name: "VueOfficePptx",
    props: ["src", "options"],
    emits: ["rendered", "error"],
    template: `
      <div class="pptx-stub">
        <button type="button" class="emit-ready" @click="$emit('rendered', { width: 160, height: 90 })" />
        <button type="button" class="emit-fail" @click="$emit('error')" />
      </div>
    `,
  },
}));

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;
const clientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");
const clientHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight");

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "clientWidth", {
    configurable: true,
    get: () => 800,
  });
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get: () => 600,
  });
});

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
  if (clientWidth) Object.defineProperty(HTMLElement.prototype, "clientWidth", clientWidth);
  if (clientHeight) Object.defineProperty(HTMLElement.prototype, "clientHeight", clientHeight);
});

function mountPptx() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const src = ref<ArrayBuffer | null>(null);
  const busy = ref(false);
  app = createApp({
    setup() {
      return () => h(PptxPreview, { src: src.value, busy: busy.value });
    },
  });
  app.mount(host);
  return { src, busy };
}

describe("PptxPreview", () => {
  it("keeps the skeleton up until the deck has rendered", async () => {
    const { src, busy } = mountPptx();
    busy.value = true;
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();

    busy.value = false;
    src.value = new ArrayBuffer(8);
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(host?.querySelector(".pptx-stub")).not.toBeNull();

    host?.querySelector<HTMLButtonElement>(".emit-ready")?.click();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
  });

  it("drops the skeleton when the deck fails", async () => {
    const { src } = mountPptx();
    src.value = new ArrayBuffer(8);
    await nextTick();
    host?.querySelector<HTMLButtonElement>(".emit-fail")?.click();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
    expect(host?.querySelector(".error")?.textContent).toBe(t("preview.pptxFailed"));
  });
});
