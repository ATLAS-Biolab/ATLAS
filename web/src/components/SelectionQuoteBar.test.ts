import { createApp, h } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import SelectionQuoteBar from "./SelectionQuoteBar.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  document.body.querySelectorAll(".selection-quote-bar").forEach((el) => el.remove());
  app = null;
  root = null;
});

describe("SelectionQuoteBar", () => {
  it("emits quote on click", () => {
    root = document.createElement("div");
    document.body.appendChild(root);
    let quoted = 0;
    app = createApp({
      render: () =>
        h(SelectionQuoteBar, {
          top: 12,
          left: 20,
          onQuote: () => {
            quoted += 1;
          },
        }),
    });
    app.mount(root);
    const btn = document.body.querySelector<HTMLButtonElement>(".selection-quote-bar");
    expect(btn?.textContent).toContain("引用");
    expect(btn?.querySelector(".ico")).toBeTruthy();
    btn?.click();
    expect(quoted).toBe(1);
  });
});
