import type { ResourceBinding } from "@/composables/useResourceCatalog";

export type ComputeAuthType = "generated_key" | "private_key" | "password";

export interface ComputeProbeSnapshot {
  hostname?: string;
  cpus?: number;
  memory_gb?: number;
  disk_free_gb?: number;
  gpus?: string[];
}

export function hostConfig(res: ResourceBinding): Record<string, unknown> {
  return (res.config && typeof res.config === "object" ? res.config : {}) as Record<string, unknown>;
}

export function hostAuthType(res: ResourceBinding): ComputeAuthType {
  const raw = String(hostConfig(res).auth_type || "generated_key");
  if (raw === "private_key" || raw === "password") return raw;
  return "generated_key";
}

export function hostEndpoint(res: ResourceBinding): string {
  const cfg = hostConfig(res);
  const user = String(cfg.username || "").trim();
  const host = String(cfg.host || "").trim();
  const port = Number(cfg.port || 22);
  const base = user ? `${user}@${host}` : host;
  return port && port !== 22 ? `${base}:${port}` : base;
}

export function hostProbe(res: ResourceBinding): ComputeProbeSnapshot | null {
  const raw = hostConfig(res).probe;
  return raw && typeof raw === "object" ? (raw as ComputeProbeSnapshot) : null;
}

export function hostHardwareChips(res: ResourceBinding): string[] {
  const probe = hostProbe(res);
  if (!probe) return [];
  const chips: string[] = [];
  if (Array.isArray(probe.gpus) && probe.gpus.length) {
    const first = String(probe.gpus[0] || "")
      .replace(/^NVIDIA\s+/i, "")
      .replace(/^GeForce\s+/i, "")
      .trim();
    chips.push(probe.gpus.length > 1 ? `${probe.gpus.length}× ${first || "GPU"}` : first || "1 GPU");
  }
  if (probe.cpus) chips.push(`${probe.cpus}C`);
  if (probe.memory_gb) chips.push(`${Math.round(probe.memory_gb)}G`);
  return chips;
}

export function buildInstallCommand(publicKey: string): string {
  const escaped = `'${publicKey.replace(/'/g, `'\\''`)}'`;
  return `mkdir -p ~/.ssh && chmod 700 ~/.ssh && printf '%s\\n' ${escaped} >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`;
}

export function generateHostSlug(name: string, host: string): string {
  const clean = (value: string) =>
    value
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9._-]+/g, "-")
      .replace(/-{2,}/g, "-")
      .replace(/^[-.]+|[-.]+$/g, "")
      .slice(0, 48);
  const candidate = clean(name) || clean(host);
  if (candidate) return candidate;
  return `host-${Math.random().toString(36).slice(2, 6)}`;
}
