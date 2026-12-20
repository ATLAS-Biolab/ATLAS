import { computed, createApp, defineComponent, h } from "vue";
import { describe, expect, it } from "vitest";
import {
  attachCardToComposer,
  canInsertIntoComposer,
  insertIntoComposer,
  registerComposerCardAttachment,
  registerComposerInsert,
} from "./useComposerInsert";

describe("useComposerInsert reactivity", () => {
  it("reactively updates computed consumers when a composer mounts and unmounts", () => {
    const canInsert = computed(() => canInsertIntoComposer());
    expect(canInsert.value).toBe(false);

    const inserted: string[] = [];
    const attached: string[] = [];

    const ComposerStub = defineComponent({
      setup() {
        registerComposerInsert((text) => inserted.push(text));
        registerComposerCardAttachment((payload) => {
          attached.push(payload.path);
          return "inserted";
        });
        return () => h("div");
      },
    });

    const host = document.createElement("div");
    const app = createApp(ComposerStub);
    app.mount(host);

    // Must reactively flip from false -> true without external triggers.
    expect(canInsert.value).toBe(true);
    expect(insertIntoComposer("hello")).toBe(true);
    expect(inserted).toEqual(["hello"]);
    expect(
      attachCardToComposer({
        path: "/workspace/a.mol",
        label: "a.mol",
        previewDataUrl: "",
      }),
    ).toBe("inserted");
    expect(attached).toEqual(["/workspace/a.mol"]);

    app.unmount();

    // Must reactively flip back to false on unmount.
    expect(canInsert.value).toBe(false);
    expect(insertIntoComposer("ignored")).toBe(false);
    expect(
      attachCardToComposer({
        path: "/workspace/b.mol",
        label: "b.mol",
        previewDataUrl: "",
      }),
    ).toBe("unavailable");
  });
});
