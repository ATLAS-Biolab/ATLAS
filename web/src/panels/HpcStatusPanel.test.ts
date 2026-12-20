import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { HpcJobItem } from "@/composables/useHpcJobs";
import HpcStatusPanel from "./HpcStatusPanel.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function job(overrides: Partial<HpcJobItem> = {}): HpcJobItem {
  return {
    job_id: "hub-101",
    service: "atlas-compute",
    job_name: "dock",
    state: "running",
    submitted_at: "2026-09-02T08:00:00Z",
    updated_at: "2026-09-02T08:10:00Z",
    kind: "hpc",
    app: "autodock-vina",
    output_dir: "/workspace/vina-out",
    input: {
      ligand: "/workspace/ligands/mol.pdbqt",
      mode: "single",
      exhaustiveness: 16,
      output_dir: "/hidden",
    },
    log_path: "/workspace/vina-out/job.log",
    message: "",
    ...overrides,
  };
}

function mount(
  items: HpcJobItem[],
  opts?: { onOpenFile?: (path: string) => void; sessionId?: string | null },
): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () =>
      h(HpcStatusPanel, {
        items,
        loading: false,
        error: "",
        sessionId: opts?.sessionId ?? null,
        onOpenFile: opts?.onOpenFile,
      }),
  });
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

describe("HpcStatusPanel", () => {
  it("shows single-line rows with queue rank only and opens detail modal on click", async () => {
    const opened: string[] = [];
    const el = mount(
      [
        job({
          job_id: "boltz-q1",
          app: "Boltz-2",
          state: "pending",
          output_dir: "/workspace/boltz_7k3g",
          queue: { position: 3 },
          input: { mode: "command", command: "boltz predict input.yaml" },
        }),
        job({
          job_id: "vina-norank",
          app: "AutoDock Vina",
          state: "pending",
          output_dir: "/workspace/vina_ext",
          queue: null,
        }),
      ],
      { onOpenFile: (p) => opened.push(p) },
    );
    await nextTick();

    const tabs = [...el.querySelectorAll(".atlas-pill-switch button")];
    expect(tabs[0]?.textContent).toContain("HPC");
    expect(tabs[0]?.classList.contains("active")).toBe(true);

    const rows = [...el.querySelectorAll(".job-row")];
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain("Boltz-2");
    expect(rows[0].textContent).toContain("排队中");
    // Panel row stays clean single-line: no workdir/job_id/time subtitle
    expect(rows[0].textContent).not.toContain("boltz_7k3g");
    expect(rows[0].textContent).not.toContain("boltz-q1");

    // Rankless external compute service shows the exact same calm queued label outside
    expect(rows[1].textContent).toContain("AutoDock Vina");
    expect(rows[1].textContent).toContain("排队中");

    // Hover no longer mounts old tooltip card
    rows[0].dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
    await nextTick();
    expect(document.getElementById("hpc-job-hover")).toBeNull();

    // Clicking row opens the detail dialog with prominent rank number
    (rows[0] as HTMLButtonElement).click();
    await nextTick();

    const dialog = el.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.textContent).toContain("Boltz-2");
    expect(dialog?.textContent).toContain("boltz-q1");
    expect(dialog?.textContent).toContain("boltz predict input.yaml");
    expect(dialog?.textContent).toContain("当前排队情况");
    expect(dialog?.querySelector(".queue-num")?.textContent).toBe("3");
    expect(dialog?.textContent).not.toContain("/ 12");

    // Clicking output directory closes dialog and emits open-file
    const dirBtn = dialog?.querySelector(".path-btn") as HTMLButtonElement | null;
    expect(dirBtn).not.toBeNull();
    dirBtn!.click();
    await nextTick();
    expect(opened).toEqual(["/workspace/boltz_7k3g"]);
    expect(el.querySelector('[role="dialog"]')).toBeNull();
  });

  it("keeps completed and failed sandbox jobs on the background tab", async () => {
    const el = mount([
      job({
        job_id: "bash_ok",
        service: "sandbox",
        kind: "sandbox",
        job_name: "vs_success_demo",
        app: "",
        state: "completed",
        started_at: "2026-09-02T08:00:00Z",
        finished_at: "2026-09-02T08:01:22Z",
      }),
      job({
        job_id: "bash_bad",
        service: "sandbox",
        kind: "sandbox",
        job_name: "vs_intentional_failure_demo",
        app: "",
        state: "failed",
        exit_code: 2,
      }),
    ]);
    await nextTick();

    expect(el.querySelector(".job-row")).toBeNull();

    const background = [...el.querySelectorAll(".atlas-pill-switch button")].find((btn) =>
      btn.textContent?.includes("后台任务"),
    ) as HTMLButtonElement | undefined;
    background!.click();
    await nextTick();

    const rows = [...el.querySelectorAll(".job-row")].map((row) => row.textContent || "");
    expect(rows.some((text) => text.includes("vs_success_demo") && text.includes("已完成"))).toBe(
      true,
    );
    expect(
      rows.some((text) => text.includes("vs_intentional_failure_demo") && text.includes("失败")),
    ).toBe(true);
  });
});
