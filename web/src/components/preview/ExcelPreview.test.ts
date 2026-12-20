import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { t } from "@/i18n";
import ExcelPreview from "./ExcelPreview.vue";

vi.mock("@vue-office/excel", () => ({
  default: {
    name: "VueOfficeExcel",
    props: ["src"],
    emits: ["rendered", "error"],
    template: `
      <div class="excel-stub">
        <button type="button" class="emit-ready" @click="$emit('rendered')" />
        <button type="button" class="emit-fail" @click="$emit('error')" />
      </div>
    `,
  },
}));
vi.mock("@vue-office/excel/lib/index.css", () => ({}));

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
});

function mountExcel() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const src = ref<string | null>(null);
  const busy = ref(false);
  app = createApp({
    setup() {
      return () => h(ExcelPreview, { src: src.value, busy: busy.value });
    },
  });
  app.mount(host);
  return { src, busy };
}

describe("ExcelPreview", () => {
  it("keeps the skeleton up until the sheet has rendered", async () => {
    const { src, busy } = mountExcel();
    busy.value = true;
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(host?.querySelector(".excel-stub")).toBeNull();

    busy.value = false;
    src.value = "https://example.test/book.xlsx";
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(host?.querySelector(".excel-stub")).not.toBeNull();

    host?.querySelector<HTMLButtonElement>(".emit-ready")?.click();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
  });

  it("drops the skeleton when the workbook fails", async () => {
    const { src } = mountExcel();
    src.value = "https://example.test/book.xlsx";
    await nextTick();
    host?.querySelector<HTMLButtonElement>(".emit-fail")?.click();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
    expect(host?.querySelector(".error")?.textContent).toBe(t("preview.excelFailed"));
  });
});
