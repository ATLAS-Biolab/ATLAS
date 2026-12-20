import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import ImageGenerationCard from "./ImageGenerationCard.vue";
import type { DisplayMessage } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

const PROMPT = "科学插画风格：一个共价小分子抑制剂从蛋白激酶ATP口袋外侧进入";

function message(partial: Partial<DisplayMessage>): DisplayMessage {
  return {
    id: "img1",
    session_id: "s1",
    message_type: "tool_call",
    display_content: "生成共价抑制剂示意图",
    tool_name: "generate_image",
    ...partial,
  };
}

function mount(msg: DisplayMessage) {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () => h(ImageGenerationCard, { message: msg }),
  });
  app.mount(root);
}

describe("ImageGenerationCard", () => {
  it("shows the generating animation and never the drawing prompt", async () => {
    mount(
      message({
        data: {
          summary: "生成共价抑制剂示意图",
          prompt: PROMPT,
          tool_params: { prompt: PROMPT },
          width: 32,
          height: 24,
        },
      }),
    );
    await nextTick();
    const text = root?.textContent || "";
    expect(text).toContain("正在生成图片");
    expect(text).not.toContain(PROMPT);
    expect(text).not.toContain("生成共价抑制剂示意图");
    expect(root?.querySelector(".igen__img")).toBeNull();
    expect(root?.querySelector("canvas")).not.toBeNull();
    const frame = root?.querySelector<HTMLElement>(".igen__frame");
    expect(frame?.style.aspectRatio).toBe("32 / 24");
    const status = root?.querySelector<HTMLElement>(".igen__status");
    expect(status?.textContent).toContain("正在生成图片");
  });

  it("does not render a finished image even when the result has a path", async () => {
    mount(
      message({
        message_type: "tool_result",
        is_error: false,
        data: {
          summary: "生成共价抑制剂示意图",
          prompt: PROMPT,
          path: "/workspace/generated/inhibitor.png",
          width: 1600,
          height: 900,
          details: `Generated /workspace/generated/inhibitor.png (${PROMPT})`,
        },
      }),
    );
    await nextTick();
    const text = root?.textContent || "";
    expect(text).not.toContain(PROMPT);
    expect(root?.querySelector("img")).toBeNull();
    expect(root?.querySelector("canvas")).not.toBeNull();
  });
});
