import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import DocxPreview from "./DocxPreview.vue";

const { renderAsync } = vi.hoisted(() => ({
  renderAsync: vi.fn(() => Promise.resolve()),
}));

vi.mock("docx-preview", () => ({ renderAsync }));

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
  renderAsync.mockReset();
  renderAsync.mockResolvedValue(undefined);
});

function mountDocx() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const data = ref<ArrayBuffer | null>(null);
  const busy = ref(false);
  app = createApp({
    setup() {
      return () => h(DocxPreview, { data: data.value, busy: busy.value });
    },
  });
  app.mount(host);
  return { data, busy };
}

describe("DocxPreview", () => {
  it("keeps the skeleton up while the file downloads and while it is laid out", async () => {
    let finish = () => {};
    renderAsync.mockImplementation(() => new Promise<void>((resolve) => { finish = resolve; }));
    const { data, busy } = mountDocx();
    busy.value = true;
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(renderAsync).not.toHaveBeenCalled();

    busy.value = false;
    data.value = new ArrayBuffer(8);
    await nextTick();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).not.toBeNull();
    expect(renderAsync).toHaveBeenCalledOnce();

    finish();
    await nextTick();
    await nextTick();
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
  });

  it("drops the skeleton when layout fails", async () => {
    renderAsync.mockRejectedValue(new Error("bad docx"));
    const { data } = mountDocx();
    data.value = new ArrayBuffer(8);
    await vi.waitFor(() => {
      expect(host?.querySelector(".error")?.textContent).toBe("bad docx");
    });
    expect(host?.querySelector(".skeleton-loader")).toBeNull();
  });
});
