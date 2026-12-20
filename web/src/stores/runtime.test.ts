import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import { useChatStore } from "@/stores/chat";
import { useRuntimeStore, type RuntimeRun } from "@/stores/runtime";

function run(sessionId: string, overrides: Partial<RuntimeRun> = {}): RuntimeRun {
  return {
    run_id: `arun_${sessionId}`,
    session_id: sessionId,
    session_title: `title ${sessionId}`,
    project_id: null,
    phase: "running",
    iteration: 1,
    started_at: "2026-08-19T00:00:00.000Z",
    elapsed_seconds: 12,
    ...overrides,
  };
}

describe("useRuntimeStore", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("indexes a snapshot by session and orders by start time", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([
      run("web_b", { started_at: "2026-08-19T00:05:00.000Z" }),
      run("web_a", { started_at: "2026-08-19T00:01:00.000Z" }),
    ]);

    expect(runtime.activeCount).toBe(2);
    expect(runtime.activeRuns.map((item) => item.session_id)).toEqual(["web_a", "web_b"]);
    expect(runtime.isRunning("web_a")).toBe(true);
    expect(runtime.isRunning("web_missing")).toBe(false);
  });

  it("merges a running event without losing the snapshot title", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a", { phase: "running", iteration: 1 })]);

    runtime.applyEvent({ session_id: "web_a", state: "running", phase: "tool_call", iteration: 3 });

    const merged = runtime.runs.get("web_a");
    expect(merged?.phase).toBe("tool_call");
    expect(merged?.iteration).toBe(3);
    // 事件不带标题，合并时不能把已知标题冲掉，否则徽标会退化成裸 session_id
    expect(merged?.session_title).toBe("title web_a");
  });

  it("adds a run the snapshot never saw", () => {
    const runtime = useRuntimeStore();

    runtime.applyEvent({
      session_id: "web_new",
      state: "running",
      run_id: "arun_new",
      project_id: "proj-1",
      started_at: "2026-08-19T00:00:00.000Z",
    });

    expect(runtime.activeCount).toBe(1);
    expect(runtime.runs.get("web_new")?.run_id).toBe("arun_new");
    expect(runtime.countForProject("proj-1")).toBe(1);
    expect(runtime.countForProject(null)).toBe(0);
  });

  it.each(["done", "failed", "cancelled", "interrupted"] as const)(
    "drops the run on terminal state %s",
    (state) => {
      const runtime = useRuntimeStore();
      runtime.applySnapshot([run("web_a")]);

      runtime.applyEvent({ session_id: "web_a", state });

      expect(runtime.activeCount).toBe(0);
      expect(runtime.isRunning("web_a")).toBe(false);
      expect(runtime.settled.web_a).toBe(state);
    },
  );

  it("clears a remembered ending when the session starts again", () => {
    const runtime = useRuntimeStore();
    runtime.applyEvent({ session_id: "web_a", state: "cancelled" });

    runtime.applyEvent({ session_id: "web_a", state: "running", run_id: "arun_next" });

    expect(runtime.settled.web_a).toBeUndefined();
    expect(runtime.isRunning("web_a")).toBe(true);
  });

  it("ignores an event with no session id", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a")]);

    runtime.applyEvent({ session_id: "", state: "running" });

    expect(runtime.activeCount).toBe(1);
  });

  it("survives switching the session on screen", () => {
    const runtime = useRuntimeStore();
    const chat = useChatStore();
    runtime.applySnapshot([run("web_a")]);

    // switchToSession 会清掉 chat store 的当前会话状态；跨会话运行态必须不受影响
    chat.setQuerying(false);
    chat.setMessages([]);
    chat.setChatId("web_other");

    expect(runtime.isRunning("web_a")).toBe(true);
    expect(runtime.activeCount).toBe(1);
  });

  it("recomputes elapsed from started_at", () => {
    const runtime = useRuntimeStore();
    const startedAt = new Date(Date.now() - 90_000).toISOString();
    runtime.applySnapshot([run("web_a", { started_at: startedAt, elapsed_seconds: 0 })]);

    runtime.refreshElapsed();

    expect(runtime.runs.get("web_a")!.elapsed_seconds).toBeGreaterThanOrEqual(89);
  });

  it("keeps elapsed at zero for an unparseable timestamp", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a", { started_at: "not-a-date", elapsed_seconds: 5 })]);

    runtime.refreshElapsed();

    expect(runtime.runs.get("web_a")!.elapsed_seconds).toBe(0);
  });

  it("replaces state on a fresh snapshot and tracks degraded", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a"), run("web_b")]);

    runtime.applySnapshot([run("web_c")], true);

    expect(runtime.activeRuns.map((item) => item.session_id)).toEqual(["web_c"]);
    expect(runtime.degraded).toBe(true);
  });

  it("updates a title only for a tracked run", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a")]);

    runtime.setTitle("web_a", "renamed");
    runtime.setTitle("web_unknown", "ignored");

    expect(runtime.runs.get("web_a")?.session_title).toBe("renamed");
    expect(runtime.runs.has("web_unknown")).toBe(false);
  });

  it("clears everything on logout", () => {
    const runtime = useRuntimeStore();
    runtime.applySnapshot([run("web_a")], true);

    runtime.clear();

    expect(runtime.activeCount).toBe(0);
    expect(runtime.degraded).toBe(false);
  });

  it("treats accepted as active while distinguishing accepted phase from running", () => {
    const runtime = useRuntimeStore();
    runtime.applyEvent({ session_id: "web_a", state: "failed", run_id: "arun_old" });
    expect(runtime.settled.web_a).toBe("failed");

    runtime.applyEvent({ session_id: "web_a", state: "accepted", run_id: "arun_acc" });
    expect(runtime.isRunning("web_a")).toBe(true);
    expect(runtime.settled.web_a).toBeUndefined();
    expect(runtime.runs.get("web_a")?.phase).toBe("accepted");

    runtime.applyEvent({
      session_id: "web_a",
      state: "running",
      run_id: "arun_acc",
      phase: "running",
    });
    expect(runtime.isRunning("web_a")).toBe(true);
    expect(runtime.runs.get("web_a")?.phase).toBe("running");

    runtime.applyEvent({ session_id: "web_a", state: "done", run_id: "arun_acc" });
    expect(runtime.isRunning("web_a")).toBe(false);
    expect(runtime.settled.web_a).toBe("done");
  });
});
