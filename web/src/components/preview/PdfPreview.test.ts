import { createApp, h, nextTick, ref } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { t } from "@/i18n";
import PdfPreview from "./PdfPreview.vue";

vi.mock("vue-pdf-embed", () => ({
  default: {
    name: "VuePdfEmbed",
    props: ["source", "width"],
    emits: ["loaded", "loading-failed", "rendering-failed"],
    template: `
      <div class="pdf-embed-stub">
        <button type="button" class="emit-loaded" @click="$emit('loaded')" />
        <button type="button" class="emit-fail" @click="$emit('loading-failed')" />
      </div>
    `,
  },
}));
vi.mock("vue-pdf-embed/dist/styles/annotationLayer.css", () => ({}));
vi.mock("vue-pdf-embed/dist/styles/textLayer.css", () => ({}));

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;
const clientWidth = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, "clientWidth", {
    configurable: true,
    get: () => 800,
  });
});

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
  if (clientWidth) Object.defineProperty(HTMLElement.prototype, "clientWidth", clientWidth);
});

function mountPreview() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const source = ref<string | null>(null);
  const busy = ref(false);
  app = createApp({
    setup() {
      return () => h(PdfPreview, { source: source.value, busy: busy.value });
    },
  });
  app.mount(host);
  return { source, busy };
}

describe("PdfPreview", () => {
  it("keeps the skeleton up until the document has loaded", async () => {
    const { source, busy } = mountPreview();
    busy.value = true;
    await nextTick();

    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(host?.querySelector(".pdf-embed-stub")).toBeNull();
    expect(host?.querySelector(".skeleton-loader")?.getAttribute("aria-label")).toBe(
      t("common.loading"),
    );

    busy.value = false;
    source.value = "https://example.test/book.pdf";
    await nextTick();

    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(host?.querySelector(".pdf-embed-stub")).not.toBeNull();

    host?.querySelector<HTMLButtonElement>(".emit-loaded")?.click();
    await nextTick();

    expect(host?.querySelector(".skeleton-loader")).toBeNull();
    expect(host?.querySelector(".pdf-embed-stub")).not.toBeNull();
  });

  it("drops the skeleton when loading fails", async () => {
    const { source } = mountPreview();
    source.value = "https://example.test/book.pdf";
    await nextTick();

    host?.querySelector<HTMLButtonElement>(".emit-fail")?.click();
    await nextTick();

    expect(host?.querySelector(".skeleton-loader")).toBeNull();
    expect(host?.querySelector(".error")?.textContent).toBe(t("preview.pdfFailed"));
  });

  it("shows the skeleton again when the file changes", async () => {
    const { source } = mountPreview();
    source.value = "https://example.test/a.pdf";
    await nextTick();
    host?.querySelector<HTMLButtonElement>(".emit-loaded")?.click();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();

    source.value = "https://example.test/b.pdf";
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
  });
});
