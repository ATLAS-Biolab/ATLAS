import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  HPC_JOB_POLL_MS,
  isActiveHpcJob,
  isSandboxJob,
  useHpcJobs,
  type HpcJobItem,
} from "@/composables/useHpcJobs";
import { useAuthStore } from "@/stores/auth";

function job(overrides: Partial<HpcJobItem>): HpcJobItem {
  return {
    job_id: "1",
    service: "slurm",
    job_name: "vina",
    state: "pending",
    submitted_at: "2026-08-27T00:00:00Z",
    updated_at: "2026-08-27T00:00:00Z",
    kind: "hpc",
    ...overrides,
  };
}

function jsonResponse(items: HpcJobItem[]): Response {
  return {
    ok: true,
    json: async () => ({ items }),
  } as Response;
}

describe("useHpcJobs helpers", () => {
  it("treats sandbox kind or service as background jobs", () => {
    expect(isSandboxJob(job({ kind: "sandbox", service: "sandbox" }))).toBe(true);
    expect(isSandboxJob(job({ kind: "hpc", service: "slurm" }))).toBe(false);
  });

  it("counts pending and running as active", () => {
    expect(isActiveHpcJob(job({ state: "pending" }))).toBe(true);
    expect(isActiveHpcJob(job({ state: "running" }))).toBe(true);
    expect(isActiveHpcJob(job({ state: "completed" }))).toBe(false);
  });
});

describe("useHpcJobs", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useAuthStore().setSession("auth_test", "tester");
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls while jobs are pending or running and stops when they finish", async () => {
    vi.useFakeTimers();
    const pending = job({ job_id: "6", state: "pending" });
    const running = job({ job_id: "6", state: "running" });
    const done = job({ job_id: "6", state: "completed" });
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse([pending]))
      .mockResolvedValueOnce(jsonResponse([running]))
      .mockResolvedValueOnce(jsonResponse([done]));

    const hpc = useHpcJobs();
    await hpc.refresh("web_abc");
    expect(hpc.items.value).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(HPC_JOB_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(hpc.items.value[0]?.state).toBe("running");

    await vi.advanceTimersByTimeAsync(HPC_JOB_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(hpc.items.value[0]?.state).toBe("completed");

    await vi.advanceTimersByTimeAsync(HPC_JOB_POLL_MS);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("does not clear the list when a silent poll fails", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(jsonResponse([job({ job_id: "6", state: "running" })]))
      .mockRejectedValueOnce(new Error("network"));

    const hpc = useHpcJobs();
    await hpc.refresh("web_abc");
    await hpc.refresh(undefined, { silent: true });
    expect(hpc.items.value).toHaveLength(1);
    expect(hpc.items.value[0]?.job_id).toBe("6");
    expect(hpc.error.value).toBe("network");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    hpc.clear();
  });

  it("does not flip the panel into loading on a silent refresh", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(() => new Promise(() => undefined));

    const hpc = useHpcJobs();
    const pending = hpc.refresh("web_abc", { silent: true });
    expect(hpc.loading.value).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    void pending;
    hpc.clear();
  });

  it("coalesces rapid debounced silent refreshes into a single fetch", async () => {
    vi.useFakeTimers();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse([job({ job_id: "7", state: "running" })]));

    const hpc = useHpcJobs();
    await hpc.refresh("web_abc");
    expect(fetchMock).toHaveBeenCalledTimes(1);

    for (let i = 0; i < 5; i += 1) {
      void hpc.refresh("web_abc", { silent: true, debounceMs: 250 });
    }
    expect(fetchMock).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(260);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    hpc.clear();
  });
});
