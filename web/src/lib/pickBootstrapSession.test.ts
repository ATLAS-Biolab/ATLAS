import { describe, expect, it } from "vitest";
import { pickBootstrapSessionId } from "@/lib/pickBootstrapSession";

const titled = {
  id: "web_f6eadfeaeacf",
  title: "沙箱 which 失败",
};
const olderTitled = {
  id: "web_aaaaaaaaaaaa",
  title: "更早的对话",
};
const placeholder = {
  id: "web_a500cfd97112",
  title: "",
};

describe("pickBootstrapSessionId", () => {
  it("prefers the newest titled session over an untitled placeholder", () => {
    expect(pickBootstrapSessionId([placeholder, titled, olderTitled])).toBe(titled.id);
  });

  it("keeps a stored titled session even when a newer placeholder exists", () => {
    expect(
      pickBootstrapSessionId([placeholder, titled, olderTitled], {
        storedSessionId: olderTitled.id,
      }),
    ).toBe(olderTitled.id);
  });

  it("ignores a stored placeholder when a titled session exists", () => {
    expect(
      pickBootstrapSessionId([placeholder, titled], {
        storedSessionId: placeholder.id,
      }),
    ).toBe(titled.id);
  });

  it("honors an explicit preferred id even if it is untitled", () => {
    expect(
      pickBootstrapSessionId([placeholder, titled], {
        preferredSessionId: placeholder.id,
        storedSessionId: titled.id,
      }),
    ).toBe(placeholder.id);
  });

  it("falls back to the placeholder when the project has no titled chats", () => {
    expect(
      pickBootstrapSessionId([placeholder], {
        storedSessionId: placeholder.id,
      }),
    ).toBe(placeholder.id);
  });

  it("returns null when there is nothing to reopen", () => {
    expect(pickBootstrapSessionId([])).toBeNull();
  });

  it("ignores preferred ids that are not in the project list", () => {
    expect(
      pickBootstrapSessionId([titled], {
        preferredSessionId: "web_ffffffffffff",
      }),
    ).toBe(titled.id);
  });
});
