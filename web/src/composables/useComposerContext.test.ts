import { effectScope, nextTick, ref } from "vue";
import { describe, expect, it } from "vitest";
import { useComposerContext } from "./useComposerContext";

describe("useComposerContext", () => {
  it("omits UI-only icon fields from the WS payload", () => {
    const ctx = useComposerContext();
    ctx.addMention({
      kind: "resource",
      id: "res_pluginpack01",
      label: "ExampleHub",
      slug: "examplehub",
      intent: "invoke",
      resource_kind: "plugin",
      icon_url: "/api/resources/plugin-packs/examplehub/icon?v=0.1.0",
    });
    expect(ctx.serialize()).toEqual({
      mentions: [
        {
          kind: "resource",
          id: "res_pluginpack01",
          label: "ExampleHub",
          slug: "examplehub",
          intent: "invoke",
          resource_kind: "plugin",
        },
      ],
      slash_command: null,
    });
    expect(ctx.serialize().mentions[0]).not.toHaveProperty("icon_url");
  });

  it("clears draft mentions when the session changes", async () => {
    const scope = effectScope();
    const sessionId = ref<string | null>("chat_a");
    const ctx = scope.run(() => useComposerContext(() => sessionId.value));
    if (!ctx) throw new Error("effect scope failed");
    ctx.addMention({
      kind: "resource",
      id: "res_pluginpack01",
      label: "ExampleHub",
      slug: "examplehub",
      icon_url: "/api/resources/plugin-packs/examplehub/icon",
    });
    expect(ctx.hasMentions.value).toBe(true);

    sessionId.value = "chat_b";
    await nextTick();
    expect(ctx.hasMentions.value).toBe(false);
    expect(ctx.serialize().mentions).toEqual([]);
    scope.stop();
  });
});
