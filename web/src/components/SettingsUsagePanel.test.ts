import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SettingsUsagePanel from "./SettingsUsagePanel.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { GIB, type StorageQuota } from "@/lib/storageQuota";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;

async function flush() {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

function makeQuota(overrides: Partial<StorageQuota> = {}): StorageQuota {
  return {
    used_bytes: 623 * 1024 ** 2,
    quota_bytes: 5 * GIB,
    quota_source: "default",
    file_count: 1284,
    scanned_at: "2026-11-18T11:49:27Z",
    pending: false,
    ...overrides,
  };
}

function makeTokenUsageResponse(totalTokens = 12_500) {
  return new Response(
    JSON.stringify({
      username: "alice",
      prompt_tokens: totalTokens > 0 ? 10_000 : 0,
      completion_tokens: totalTokens > 0 ? totalTokens - 10_000 : 0,
      total_tokens: totalTokens,
      cached_tokens: 0,
      calls: totalTokens > 0 ? 3 : 0,
      buckets: [],
    }),
  );
}

function stubUsageFetch(
  quotaHandler: () => Promise<Response> | Response,
  tokenHandler: () => Promise<Response> | Response = () => makeTokenUsageResponse(),
) {
  const fetcher = vi.fn(async (url: string) => {
    if (String(url).startsWith("/api/filesystem/quota")) {
      return quotaHandler();
    }
    if (String(url).startsWith("/api/usage")) {
      return tokenHandler();
    }
    return new Response("{}", { status: 404 });
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

async function mountPanel() {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(SettingsUsagePanel) });
  app.mount(root);
  await flush();
}

describe("SettingsUsagePanel", () => {
  beforeEach(() => {
    localStorage.clear();
    setActivePinia(createPinia());
    __resetLocaleForTests();
    setLocalePreference("zh-CN");
    useAuthStore().setSession("cookie", "alice", "csrf");
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 1;
    });
  });

  afterEach(() => {
    app?.unmount();
    app = null;
    root?.remove();
    vi.unstubAllGlobals();
  });

  it("renders a loading skeleton before quota resolves", async () => {
    let resolveFetch!: (res: Response) => void;
    stubUsageFetch(
      () => new Promise<Response>((resolve) => { resolveFetch = resolve; }),
    );

    await mountPanel();
    expect(root.querySelector(".storage-card--skeleton")).not.toBeNull();

    resolveFetch(new Response(JSON.stringify(makeQuota())));
    await flush();
    expect(root.querySelector(".storage-card--skeleton")).toBeNull();
    expect(root.querySelector('.storage-card[data-state="normal"]')).not.toBeNull();
  });

  it("renders restrained single-pass metrics, bar, legend, timestamp, and token usage card", async () => {
    stubUsageFetch(() => new Response(JSON.stringify(makeQuota())));

    await mountPanel();

    const card = root.querySelector(".storage-card")!;
    expect(card.getAttribute("data-state")).toBe("normal");
    expect(card.querySelector(".amount-num")?.textContent).toBe("623");
    expect(card.querySelector(".amount-unit")?.textContent).toBe("MB");
    expect(card.querySelector(".amount-limit")?.textContent).toBe("5.00 GB");
    expect(card.querySelector(".metric-percent")?.textContent?.trim()).toBe("12.2%");
    expect(card.querySelectorAll(".legend-item")).toHaveLength(2);
    expect(card.querySelector(".legend-num")?.textContent).toBe("4.39 GB");
    expect(card.querySelector(".usage-scanned")?.textContent).toContain("统计于");

    const tokenCard = root.querySelector(".token-card")!;
    expect(tokenCard).not.toBeNull();
    expect(tokenCard.querySelector(".amount-num")?.textContent).toBe("12.5");
    expect(tokenCard.querySelector(".amount-unit")?.textContent).toBe("K");
  });

  it("switches to warning state at 90% or above while keeping free legend", async () => {
    stubUsageFetch(() =>
      new Response(
        JSON.stringify(
          makeQuota({
            used_bytes: Math.round(4.6 * GIB),
            quota_bytes: 5 * GIB,
          }),
        ),
      ),
    );

    await mountPanel();

    const card = root.querySelector(".storage-card")!;
    expect(card.getAttribute("data-state")).toBe("warning");
    expect(card.querySelector(".metric-percent.is-warning")?.textContent?.trim()).toBe("92%");
    expect(card.querySelectorAll(".legend-item")).toHaveLength(2);
  });

  it("caps bar at 100%, hides free legend, and marks danger when over quota", async () => {
    stubUsageFetch(() =>
      new Response(
        JSON.stringify(
          makeQuota({
            used_bytes: Math.round(5.25 * GIB),
            quota_bytes: 5 * GIB,
          }),
        ),
      ),
    );

    await mountPanel();

    const card = root.querySelector(".storage-card")!;
    expect(card.getAttribute("data-state")).toBe("over");
    expect(card.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow")).toBe("100");
    expect(card.querySelector(".metric-amount.is-over")).not.toBeNull();
    expect(card.querySelectorAll(".legend-item")).toHaveLength(1);
    expect(card.querySelector(".legend-excess")?.textContent?.trim()).toBe("超出 256 MB");
  });

  it("renders unlimited quota with full bar, no duplicate percentage, and no free legend", async () => {
    stubUsageFetch(() =>
      new Response(
        JSON.stringify(
          makeQuota({
            used_bytes: 49 * 1024 ** 2,
            quota_bytes: null,
            quota_source: "unlimited",
          }),
        ),
      ),
    );

    await mountPanel();

    const card = root.querySelector(".storage-card")!;
    expect(card.getAttribute("data-state")).toBe("unlimited");
    expect(card.querySelector(".amount-limit")?.textContent).toBe("无限制");
    expect(card.querySelector(".metric-percent")).toBeNull();
    expect(card.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow")).toBe("100");
    expect(card.querySelectorAll(".legend-item")).toHaveLength(1);
    expect(card.querySelector(".meter-ticks")).toBeNull();
  });

  it("marks pending counting state and recovers cleanly on error retry without blocking token usage", async () => {
    let quotaCalls = 0;
    stubUsageFetch(
      () => {
        quotaCalls += 1;
        if (quotaCalls === 1) return new Response("err", { status: 500 });
        return new Response(JSON.stringify(makeQuota({ pending: true, scanned_at: null })));
      },
      () => makeTokenUsageResponse(24_000),
    );

    await mountPanel();
    expect(root.querySelector(".storage-card--error")).not.toBeNull();
    expect(root.textContent).toContain("用量加载失败");
    // Token usage card still renders independently when quota fails
    expect(root.querySelector(".token-card .amount-num")?.textContent).toBe("24.0");

    (root.querySelector(".storage-card--error .retry-btn") as HTMLButtonElement).click();
    await flush();

    expect(root.querySelector(".storage-card--error")).toBeNull();
    expect(root.querySelector(".pending-tag")?.textContent?.trim()).toBe("统计中");
    expect(root.querySelector(".usage-scanned")).toBeNull();
  });

  it("keeps storage card intact when token usage request fails", async () => {
    stubUsageFetch(
      () => new Response(JSON.stringify(makeQuota())),
      () => new Response("err", { status: 500 }),
    );

    await mountPanel();
    expect(root.querySelector('.storage-card[data-state="normal"]')).not.toBeNull();
    expect(root.querySelector(".token-error")).not.toBeNull();
  });
});
