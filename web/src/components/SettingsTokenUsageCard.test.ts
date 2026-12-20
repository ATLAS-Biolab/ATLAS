import { createApp, h, nextTick } from "vue";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SettingsTokenUsageCard from "./SettingsTokenUsageCard.vue";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import { useAuthStore } from "@/stores/auth";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement;

async function flush() {
  for (let i = 0; i < 12; i++) {
    await Promise.resolve();
    await nextTick();
  }
}

function makeRangePayload(overrides: Record<string, unknown> = {}) {
  const todayKey = new Date().toLocaleDateString("sv-SE");
  return {
    username: "alice",
    prompt_tokens: 98_200,
    completion_tokens: 26_300,
    total_tokens: 124_500,
    cached_tokens: 45_100,
    calls: 42,
    buckets: [
      {
        bucket: todayKey,
        prompt_tokens: 98_200,
        completion_tokens: 26_300,
        total_tokens: 124_500,
        cached_tokens: 45_100,
        calls: 42,
        models: {
          "deepseek-v4-flash": {
            prompt_tokens: 76_200,
            completion_tokens: 22_200,
            total_tokens: 98_400,
            cached_tokens: 34_000,
            calls: 28,
          },
          "claude-sonnet-4-6": {
            prompt_tokens: 22_000,
            completion_tokens: 4_100,
            total_tokens: 26_100,
            cached_tokens: 11_100,
            calls: 14,
          },
        },
      },
    ],
    ...overrides,
  };
}

function makeAllTimePayload(modelCount = 2) {
  const models = Array.from({ length: modelCount }, (_, idx) => ({
    model: `model-${idx + 1}`,
    prompt_tokens: (modelCount - idx) * 10_000,
    completion_tokens: (modelCount - idx) * 2_000,
    total_tokens: (modelCount - idx) * 12_000,
    cached_tokens: (modelCount - idx) * 1_000,
    calls: idx + 1,
  }));
  return {
    username: "alice",
    prompt_tokens: models.reduce((acc, m) => acc + m.prompt_tokens, 0),
    completion_tokens: models.reduce((acc, m) => acc + m.completion_tokens, 0),
    total_tokens: models.reduce((acc, m) => acc + m.total_tokens, 0),
    cached_tokens: models.reduce((acc, m) => acc + m.cached_tokens, 0),
    calls: models.reduce((acc, m) => acc + m.calls, 0),
    models,
  };
}

async function mountCard() {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(SettingsTokenUsageCard) });
  app.mount(root);
  await flush();
}

function tabButton(label: string): HTMLButtonElement {
  return [...root.querySelectorAll<HTMLButtonElement>(".range-switch button")].find(
    (btn) => btn.textContent?.trim() === label,
  )!;
}

describe("SettingsTokenUsageCard", () => {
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

  it("renders loading skeleton first, then token-first metrics, trend bars, and model breakdown", async () => {
    let resolveFetch!: (res: Response) => void;
    const fetcher = vi.fn(
      (_url: string, _init?: RequestInit) =>
        new Promise<Response>((resolve) => {
          resolveFetch = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetcher);

    await mountCard();
    expect(root.querySelector(".token-skeleton")).not.toBeNull();
    expect(String(fetcher.mock.calls[0]?.[0])).toContain("/api/usage?");
    expect(String(fetcher.mock.calls[0]?.[0])).toContain("group_by=day");
    expect(String(fetcher.mock.calls[0]?.[0])).toContain("tz_offset=");

    resolveFetch(new Response(JSON.stringify(makeRangePayload())));
    await flush();

    expect(root.querySelector(".token-skeleton")).toBeNull();
    expect(root.querySelector(".amount-num")?.textContent).toBe("124.5");
    expect(root.querySelector(".amount-unit")?.textContent).toBe("K");
    expect(root.querySelector(".metric-calls")?.textContent?.trim()).toBe("42 次调用");
    expect(root.querySelector(".cache-rate")?.textContent?.trim()).toBe("命中率 46%");
    // Token-first: no CNY currency symbol shown
    expect(root.textContent).not.toContain("¥");

    const bars = root.querySelectorAll<HTMLButtonElement>(".trend-col");
    expect(bars).toHaveLength(7);
    // Focus last bar (today) and verify live readout updates
    bars[6].dispatchEvent(new Event("focus"));
    await flush();
    expect(root.querySelector(".trend-readout")?.textContent).toContain("124.5K");
    expect(root.querySelector(".trend-readout")?.textContent).toContain("42 次");

    const modelNames = [...root.querySelectorAll(".model-name")].map((el) => el.textContent?.trim());
    expect(modelNames).toEqual(["deepseek-v4-flash", "claude-sonnet-4-6"]);
  });

  it("switches presets between today, 30d, and all-time and expands >5 models", async () => {
    const fetcher = vi.fn(async (url: string) => {
      if (!url.includes("?")) {
        return new Response(JSON.stringify(makeAllTimePayload(7)));
      }
      return new Response(JSON.stringify(makeRangePayload()));
    });
    vi.stubGlobal("fetch", fetcher);

    await mountCard();
    expect(root.querySelectorAll(".trend-col")).toHaveLength(7);

    // Switch to Today -> single day hides trend section
    tabButton("今日").click();
    await flush();
    expect(root.querySelector(".trend-section")).toBeNull();

    // Switch to 30d -> renders 30 dense bars and sparse axis labels
    tabButton("近 30 天").click();
    await flush();
    expect(root.querySelectorAll(".trend-col")).toHaveLength(30);
    expect(root.querySelector(".trend-plot.is-dense")).not.toBeNull();
    expect(root.querySelectorAll(".trend-axis--sparse span")).toHaveLength(5);

    // Switch to All -> calls bare /api/usage and collapses >5 models by default
    tabButton("全部").click();
    await flush();
    expect(fetcher.mock.calls.at(-1)?.[0]).toBe("/api/usage");
    expect(root.querySelector(".trend-section")).toBeNull();
    expect(root.querySelectorAll(".model-item")).toHaveLength(5);

    const toggle = root.querySelector<HTMLButtonElement>(".models-toggle")!;
    expect(toggle.textContent?.trim()).toBe("展开全部 7 个模型");
    toggle.click();
    await flush();
    expect(root.querySelectorAll(".model-item")).toHaveLength(7);
    expect(toggle.textContent?.trim()).toBe("收起");
  });

  it("shows calm empty state for zero usage while keeping preset switcher active", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            username: "alice",
            prompt_tokens: 0,
            completion_tokens: 0,
            total_tokens: 0,
            cached_tokens: 0,
            calls: 0,
            buckets: [],
          }),
        ),
      ),
    );

    await mountCard();
    expect(root.querySelector(".amount-num")?.textContent).toBe("0");
    expect(root.querySelector(".token-empty")?.textContent).toContain("暂无 Token 消耗记录");
    expect(root.querySelector(".io-track")).toBeNull();
    expect(root.querySelectorAll(".range-switch button")).toHaveLength(4);
  });

  it("recovers from error via retry and ignores stale out-of-order preset responses", async () => {
    let resolveSlowToday!: (res: Response) => void;
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response("err", { status: 500 }))
      .mockResolvedValueOnce(new Response(JSON.stringify(makeRangePayload())))
      .mockImplementationOnce(
        () => new Promise<Response>((resolve) => { resolveSlowToday = resolve; }),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify(makeAllTimePayload(1))));
    vi.stubGlobal("fetch", fetcher);

    await mountCard();
    expect(root.querySelector(".token-error")).not.toBeNull();
    expect(root.textContent).toContain("Token 用量加载失败");

    root.querySelector<HTMLButtonElement>(".retry-btn")!.click();
    await flush();
    expect(root.querySelector(".token-error")).toBeNull();
    expect(root.querySelector(".amount-num")?.textContent).toBe("124.5");

    // Rapid switch: 今日 (slow) -> 全部 (fast). When slow 今日 resolves late, it must not overwrite 全部.
    tabButton("今日").click();
    await nextTick();
    tabButton("全部").click();
    await flush();
    expect(root.querySelector(".amount-num")?.textContent).toBe("12.0");

    resolveSlowToday(new Response(JSON.stringify(makeRangePayload({ total_tokens: 999_000 }))));
    await flush();
    expect(root.querySelector(".amount-num")?.textContent).toBe("12.0");
  });
});
