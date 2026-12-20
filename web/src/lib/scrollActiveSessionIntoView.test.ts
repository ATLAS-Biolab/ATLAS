import { describe, expect, it, vi } from "vitest";
import { scrollActiveSessionIntoView } from "./scrollActiveSessionIntoView";

describe("scrollActiveSessionIntoView", () => {
  it("scrolls the active session row into view", () => {
    const root = document.createElement("div");
    root.innerHTML =
      `<button class="sess-item">a</button>` +
      `<button class="sess-item active">b</button>`;
    const active = root.querySelector(".active") as HTMLElement;
    const scrollIntoView = vi.fn();
    active.scrollIntoView = scrollIntoView;

    scrollActiveSessionIntoView(root);
    expect(scrollIntoView).toHaveBeenCalledWith({ block: "center", inline: "nearest" });
  });

  it("no-ops when there is no active row", () => {
    const root = document.createElement("div");
    root.innerHTML = `<button class="sess-item">a</button>`;
    expect(() => scrollActiveSessionIntoView(root)).not.toThrow();
  });
});
