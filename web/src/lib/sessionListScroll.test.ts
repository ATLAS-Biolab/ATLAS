import { describe, expect, it, vi } from "vitest";
import { isNearListBottom, listNeedsMoreFill, maybeFillSessionList } from "./sessionListScroll";

function box(partial: { scrollTop?: number; clientHeight: number; scrollHeight: number }): HTMLElement {
  return partial as HTMLElement;
}

describe("sessionListScroll", () => {
  it("treats the last 48px as near bottom", () => {
    expect(isNearListBottom(box({ scrollTop: 352, clientHeight: 320, scrollHeight: 720 }))).toBe(true);
    expect(isNearListBottom(box({ scrollTop: 0, clientHeight: 320, scrollHeight: 720 }))).toBe(false);
  });

  it("fills only when the list cannot scroll and more pages exist", () => {
    const loadMore = vi.fn();
    maybeFillSessionList(box({ clientHeight: 320, scrollHeight: 300 }), {
      hasMore: true,
      loadingMore: false,
      loadMore,
    });
    expect(loadMore).toHaveBeenCalledTimes(1);

    loadMore.mockClear();
    maybeFillSessionList(box({ clientHeight: 320, scrollHeight: 640 }), {
      hasMore: true,
      loadingMore: false,
      loadMore,
    });
    expect(loadMore).not.toHaveBeenCalled();
    expect(listNeedsMoreFill(box({ clientHeight: 0, scrollHeight: 0 }))).toBe(false);
  });
});
