import { createApp, h, nextTick, ref } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import AtlasPillSwitch from "./AtlasPillSwitch.vue";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
});

function stubBox(button: HTMLButtonElement, width: number, left: number) {
  Object.defineProperty(button, "offsetWidth", { configurable: true, value: width });
  Object.defineProperty(button, "offsetLeft", { configurable: true, value: left });
}

function mountSwitch() {
  host = document.createElement("div");
  document.body.appendChild(host);
  const index = ref(0);
  app = createApp({
    setup: () => ({ index }),
    render: () =>
      h(
        AtlasPillSwitch,
        { count: 2, index: index.value },
        {
          default: () => [
            h("button", { type: "button", class: index.value === 0 ? "active" : "" }, "聊天"),
            h("button", { type: "button", class: index.value === 1 ? "active" : "" }, "工作"),
          ],
        },
      ),
  });
  app.mount(host);
  const root = host.querySelector<HTMLElement>(".atlas-pill-switch");
  if (!root) throw new Error("missing switch");
  const buttons = [...root.querySelectorAll<HTMLButtonElement>("button")];
  stubBox(buttons[0]!, 48, 3);
  stubBox(buttons[1]!, 56, 51);
  return { index, root };
}

describe("AtlasPillSwitch", () => {
  it("slides the thumb to the selected option", async () => {
    const { index, root } = mountSwitch();
    index.value = 1;
    await nextTick();
    await nextTick();
    expect(root.style.getPropertyValue("--thumb-width")).toBe("56px");
    expect(root.style.getPropertyValue("--thumb-x")).toBe("51px");
  });
});
