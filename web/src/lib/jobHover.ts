/** 计算面板作业悬浮气泡：输入展示与贴边定位。 */

export const HIDDEN_JOB_INPUT_KEYS = new Set([
  "output_dir",
  "dest",
  "cpu",
  "files",
  "runner",
  "workdir",
  "service",
  "resources",
  "log_path",
  "remote_handle",
]);

const GAP = 8;
const MARGIN = 8;
const DEFAULT_WIDTH = 360;
const DEFAULT_HEIGHT = 280;

export type JobHoverPosition = {
  top: number;
  left: number;
  maxHeight: number;
};

export function jobDisplayName(job: {
  app?: string;
  job_name?: string;
  job_id: string;
}): string {
  const name = (job.app || job.job_name || "").trim();
  return name || job.job_id;
}

export function formatJobInputValue(value: unknown): string {
  if (value == null || value === "") return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function jobInputEntries(
  input: Record<string, unknown> | null | undefined,
): Array<{ key: string; value: string }> {
  if (!input || typeof input !== "object" || Array.isArray(input)) return [];
  return Object.entries(input)
    .filter(([key]) => !HIDDEN_JOB_INPUT_KEYS.has(key))
    .map(([key, value]) => ({ key, value: formatJobInputValue(value) }))
    .filter((entry) => entry.value !== "");
}

export function placeHoverBeside(
  anchor: Pick<DOMRect, "top" | "bottom" | "left" | "right">,
  viewport: { width: number; height: number },
  opts?: { width?: number; height?: number; gap?: number },
): JobHoverPosition {
  const gap = opts?.gap ?? GAP;
  const width = Math.min(opts?.width ?? DEFAULT_WIDTH, viewport.width - MARGIN * 2);
  const height = Math.min(opts?.height ?? DEFAULT_HEIGHT, viewport.height - MARGIN * 2);
  const spaceRight = viewport.width - anchor.right - gap - MARGIN;
  const spaceLeft = anchor.left - gap - MARGIN;
  const placeRight = spaceRight >= width || spaceRight >= spaceLeft;
  let left = placeRight ? anchor.right + gap : anchor.left - gap - width;
  left = Math.min(Math.max(MARGIN, left), Math.max(MARGIN, viewport.width - width - MARGIN));
  let top = anchor.top;
  top = Math.min(Math.max(MARGIN, top), Math.max(MARGIN, viewport.height - height - MARGIN));
  return {
    top,
    left,
    maxHeight: Math.max(80, viewport.height - top - MARGIN),
  };
}
