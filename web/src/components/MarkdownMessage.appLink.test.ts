import { createApp, h, nextTick } from "vue";
import { createPinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";
import MarkdownMessage from "./MarkdownMessage.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

function mountWithRouter(content: string, push: (href: string) => void): HTMLElement {
  const el = document.createElement("div");
  document.body.appendChild(el);
  root = el;
  app = createApp({ render: () => h(MarkdownMessage, { content }) });
  app.use(createPinia());
  app.config.globalProperties.$router = { push } as never;
  app.mount(el);
  return el;
}

describe("MarkdownMessage in-app links (ASST-22)", () => {
  it("opens /agent links in place through the router", async () => {
    const push = vi.fn();
    const el = mountWithRouter("Open [Docking run](/agent?project=p1&session=web_0123456789ab).", push);
    await nextTick();
    const link = el.querySelector<HTMLAnchorElement>("a.md-app-link");
    expect(link).not.toBeNull();
    expect(link?.getAttribute("target")).toBeNull();
    link?.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 }));
    expect(push).toHaveBeenCalledWith("/agent?project=p1&session=web_0123456789ab");
  });

  it("leaves modifier clicks to the browser", async () => {
    const push = vi.fn();
    const el = mountWithRouter("[Assistant](/assistant)", push);
    await nextTick();
    const event = new MouseEvent("click", { bubbles: true, cancelable: true, metaKey: true });
    el.querySelector("a.md-app-link")?.dispatchEvent(event);
    expect(push).not.toHaveBeenCalled();
  });

  it("still degrades other relative links to plain text", async () => {
    const el = mountWithRouter("[settings](/settings/secrets)", vi.fn());
    await nextTick();
    expect(el.querySelector("a.md-app-link")).toBeNull();
    expect(el.querySelector(".md-plain-link")?.textContent).toBe("settings");
  });

  it("allows single-slash app routes when allowAppLinks is true, while blocking protocol-relative", async () => {
    const push = vi.fn();
    root = document.createElement("div");
    document.body.appendChild(root);
    app = createApp({
      render: () =>
        h(MarkdownMessage, {
          content: "[项目](/projects) 与 [外站](//evil.com/x)",
          allowAppLinks: true,
        }),
    });
    app.use(createPinia());
    app.config.globalProperties.$router = { push } as never;
    app.mount(root);
    await nextTick();
    const links = root.querySelectorAll<HTMLAnchorElement>("a.md-app-link");
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute("href")).toBe("/projects");
    links[0].dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 }));
    expect(push).toHaveBeenCalledWith("/projects");
  });
});
