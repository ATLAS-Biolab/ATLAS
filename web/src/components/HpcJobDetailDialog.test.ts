import { createPinia } from "pinia";
import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HpcJobItem } from "@/composables/useHpcJobs";
import HpcJobDetailDialog from "./HpcJobDetailDialog.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function flushPromises(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function makeJob(overrides: Partial<HpcJobItem> = {}): HpcJobItem {
  return {
    job_id: "job-boltz-01",
    service: "atlas-compute",
    job_name: "boltz-run",
    app: "Boltz-2",
    state: "completed",
    submitted_at: "2026-09-20T08:00:00Z",
    started_at: "2026-09-20T08:00:10Z",
    finished_at: "2026-09-20T08:01:32Z",
    updated_at: "2026-09-20T08:01:32Z",
    kind: "hpc",
    exit_code: 0,
    output_dir: "/workspace/boltz_run",
    log_path: "/workspace/boltz_run/job.log",
    input: {
      mode: "command",
      command: "boltz predict input.yaml --out_dir /job/out --use_msa_server",
      input_files: {
        "input.yaml": "/workspace/inputs/complex.yaml",
      },
    },
    ...overrides,
  };
}

function mountDialog(
  job: HpcJobItem,
  opts?: {
    sessionId?: string | null;
    onOpenFile?: (path: string) => void;
    onClose?: () => void;
    onUpdated?: (job: HpcJobItem) => void;
  },
): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(HpcJobDetailDialog, {
        open: true,
        job,
        sessionId: opts?.sessionId ?? "web_s1",
        projectId: "proj_1",
        onOpenFile: opts?.onOpenFile,
        onClose: opts?.onClose,
        onUpdated: opts?.onUpdated,
      }),
  });
  app.use(createPinia());
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
  vi.restoreAllMocks();
});

describe("HpcJobDetailDialog", () => {
  it("loads live log and workspace files, folds intermediates, and jumps to file preview on click", async () => {
    const job = makeJob();
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/log")) {
        return new Response(
          JSON.stringify({
            job_id: job.job_id,
            log: "[boltz] loading weights\n[boltz] done in 82s\n",
            log_path: "/workspace/boltz_run/job.log",
            source: "disk",
            truncated: false,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/files")) {
        return new Response(
          JSON.stringify({
            job_id: job.job_id,
            output_dir: "/workspace/boltz_run",
            exists: true,
            truncated: false,
            files: [
              {
                name: "job_model_0.cif",
                path: "/workspace/boltz_run/predictions/job_model_0.cif",
                rel_path: "predictions/job_model_0.cif",
                size: 148200,
                updated_at: "2026-09-20T08:01:30Z",
                ext: ".cif",
              },
              {
                name: "trajectory.xtc.url",
                path: "/workspace/boltz_run/trajectory.xtc.url",
                rel_path: "trajectory.xtc.url",
                size: 180,
                updated_at: "2026-09-20T08:01:31Z",
                ext: ".url",
              },
              {
                name: "manifest.json",
                path: "/workspace/boltz_run/processed/manifest.json",
                rel_path: "processed/manifest.json",
                size: 512,
                updated_at: "2026-09-20T08:01:20Z",
                ext: ".json",
              },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ item: job }), { status: 200 });
    });

    const opened: string[] = [];
    let closed = 0;
    const el = mountDialog(job, {
      onOpenFile: (p) => opened.push(p),
      onClose: () => {
        closed += 1;
      },
    });
    await flushPromises();
    await nextTick();

    // Overview shows command + mounted input only (no duplicated log/files)
    expect(el.textContent).toContain("boltz predict input.yaml");
    expect(el.textContent).toContain("/workspace/inputs/complex.yaml");
    expect(el.textContent).not.toContain("[boltz] done in 82s");
    expect(el.textContent).not.toContain("job_model_0.cif");

    // Switch to Log tab -> live/disk log appears
    const logTab = [...el.querySelectorAll(".sheet-nav button")].find((btn) =>
      btn.textContent?.includes("日志"),
    ) as HTMLButtonElement | undefined;
    expect(logTab).toBeTruthy();
    logTab!.click();
    await nextTick();
    expect(el.textContent).toContain("[boltz] done in 82s");

    // Switch to Files tab -> primary files & folded intermediates appear
    const filesTab = [...el.querySelectorAll(".sheet-nav button")].find((btn) =>
      btn.textContent?.includes("文件"),
    ) as HTMLButtonElement | undefined;
    expect(filesTab).toBeTruthy();
    filesTab!.click();
    await nextTick();

    const primaryRows = [...el.querySelectorAll(".file-list:not(.file-list--secondary) .file-row")];
    expect(primaryRows.length).toBe(2);
    expect(primaryRows[0].textContent).toContain("job_model_0.cif");
    expect(primaryRows[1].textContent).toContain("trajectory.xtc.url");
    expect(primaryRows[1].textContent).toContain("云端大文件");
    expect(el.textContent).toContain("中间文件 (1)");

    // Clicking a file emits open-file and closes the dialog
    (primaryRows[0] as HTMLButtonElement).click();
    await nextTick();
    expect(opened).toEqual(["/workspace/boltz_run/predictions/job_model_0.cif"]);
    expect(closed).toBe(1);
  });

  it("handles rankless external pending backend and cancels active jobs cleanly", async () => {
    const job = makeJob({
      job_id: "ext-pending-1",
      state: "pending",
      service: "external-slurm",
      exit_code: null,
      started_at: "",
      finished_at: "",
      queue: null,
      input: {
        receptor: "/workspace/targets/4hsa.pdb",
        exhaustiveness: 16,
      },
    });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      if (init?.method === "POST" && url.includes("/cancel")) {
        return new Response(
          JSON.stringify({
            item: { ...job, state: "cancelled", message: "cancelled by user" },
            cancelled: true,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/log")) {
        return new Response(
          JSON.stringify({ job_id: job.job_id, log: "", log_path: "", source: "empty", truncated: false }),
          { status: 200 },
        );
      }
      if (url.includes("/files")) {
        return new Response(
          JSON.stringify({ job_id: job.job_id, output_dir: job.output_dir, exists: false, files: [], truncated: false }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ item: job }), { status: 200 });
    });

    const updated: HpcJobItem[] = [];
    const el = mountDialog(job, { onUpdated: (j) => updated.push(j) });
    await flushPromises();
    await nextTick();

    // Rankless pending fallback + form parameters rendered
    expect(el.textContent).toContain("当前排队情况");
    expect(el.textContent).toContain("排队中");
    expect(el.querySelector(".queue-num")).toBeNull();
    expect(el.textContent).toContain("receptor");
    expect(el.textContent).toContain("/workspace/targets/4hsa.pdb");
    expect(el.textContent).toContain("exhaustiveness");

    // Click stop -> cancels job
    const stopBtn = el.querySelector(".hdr-stop-btn") as HTMLButtonElement | null;
    expect(stopBtn).not.toBeNull();
    stopBtn!.click();
    await flushPromises();
    await nextTick();

    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringContaining("/api/hpc/jobs/ext-pending-1/cancel"),
      expect.objectContaining({ method: "POST" }),
    );
    expect(updated.some((j) => j.state === "cancelled")).toBe(true);
  });

  it("handles diverse parameter shapes cleanly (long sequences, path arrays, nested JSON, booleans, zero)", async () => {
    const longSeq = "M".repeat(120);
    const job = makeJob({
      job_id: "compat-params-1",
      input: {
        receptor: "/workspace/targets/rec.pdb",
        ligands: ["/workspace/lig/a.sdf", "/workspace/lig/b.sdf"],
        sequence: longSeq,
        center: [14.8, 19.2, 10.4],
        seed: 0,
        use_msa: false,
        empty_str: "",
        empty_arr: [],
        extra_cfg: { steps: 200, temperature: 300 },
      },
    });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ item: job, files: [], log: "", source: "empty" }), {
        status: 200,
      }),
    );

    const opened: string[] = [];
    const el = mountDialog(job, { onOpenFile: (p) => opened.push(p) });
    await flushPromises();
    await nextTick();

    // Preserves 0 and false, skips empty values
    expect(el.textContent).toContain("seed");
    expect(el.textContent).toContain("0");
    expect(el.textContent).toContain("use_msa");
    expect(el.textContent).toContain("false");
    expect(el.textContent).not.toContain("empty_str");
    expect(el.textContent).not.toContain("empty_arr");
    // Scalar array formatted cleanly without JSON brackets
    expect(el.textContent).toContain("14.8, 19.2, 10.4");
    // Long string & nested object rendered as stacked code blocks
    expect(el.querySelectorAll(".code-well--param").length).toBe(2);
    expect(el.textContent).toContain(longSeq);
    expect(el.textContent).toContain('"temperature": 300');
    // Array of workspace paths rendered as individual clickable links
    const pathButtons = [...el.querySelectorAll(".kv-path-stack .path-btn")] as HTMLButtonElement[];
    expect(pathButtons.length).toBe(2);
    pathButtons[1].click();
    await nextTick();
    expect(opened).toEqual(["/workspace/lig/b.sdf"]);
  });
});
