import { getActivePinia } from "pinia";
import { computed, onMounted, ref } from "vue";
import {
  fetchAdminConfigSnapshot,
  patchAdminConfigBatch,
  patchAdminConfigValue,
  type AdminConfigGroup,
} from "@/api/admin";
import { t } from "@/i18n";
import { onAuthSessionChanged, useAuthStore } from "@/stores/auth";

export type ConfigFieldType = "bool" | "int" | "float" | "string" | "enum" | "string_list";

export interface ConfigSchemaItem {
  key: string;
  category: string;
  type: ConfigFieldType;
  default: unknown;
  description: string;
  hot_reload: boolean;
  writable: boolean;
  nullable?: boolean;
  /** secret 键：snapshot/effective 只回掩码；PATCH 空串=不修改、null=清除。 */
  secret: boolean;
  enum_values: string[];
  min_value: number | null;
  max_value: number | null;
}

export interface ConfigSnapshot {
  effective: Record<string, unknown>;
  overrides: Record<string, unknown>;
  ops_readonly: Record<string, unknown>;
  schema: ConfigSchemaItem[];
}

export interface SaveConfigResult {
  saved: boolean;
  refreshed: boolean;
  aborted?: boolean;
}

const snapshot = ref<ConfigSnapshot | null>(null);
const loading = ref(false);
const loadError = ref("");
const saveError = ref("");
const stale = ref(false);
const savingKey = ref("");
let inFlightLoad: Promise<boolean> | null = null;
let loadSeq = 0;
let saveSeq = 0;
let cacheEpoch = 0;

function isNonEmptyPlainObject(value: unknown): value is Record<string, unknown> {
  return (
    Boolean(value) &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value as Record<string, unknown>).length > 0
  );
}

function currentSessionIdentity(): string {
  if (!getActivePinia()) return "";
  const auth = useAuthStore();
  return `${auth.sessionRevision}:${auth.authSessionId ?? ""}:${auth.username ?? ""}:${auth.role ?? ""}`;
}

/** Clear the module-level admin config snapshot on auth switch/logout to prevent cross-user leakage. */
export function resetAdminConfigCache() {
  snapshot.value = null;
  loading.value = false;
  loadError.value = "";
  saveError.value = "";
  stale.value = false;
  savingKey.value = "";
  inFlightLoad = null;
  loadSeq += 1;
  saveSeq += 1;
  cacheEpoch += 1;
}

onAuthSessionChanged(resetAdminConfigCache);

export const __resetAdminConfigForTests = resetAdminConfigCache;

function applyConfirmedPatch(payload: unknown): boolean {
  if (!payload || typeof payload !== "object") return false;
  const record = payload as {
    effective?: unknown;
    overrides?: unknown;
  };
  if (!isNonEmptyPlainObject(record.effective)) return false;
  const nextOverrides =
    record.overrides && typeof record.overrides === "object" && !Array.isArray(record.overrides)
      ? (record.overrides as Record<string, unknown>)
      : (snapshot.value?.overrides ?? {});
  snapshot.value = {
    effective: record.effective,
    overrides: nextOverrides,
    ops_readonly: snapshot.value?.ops_readonly ?? {},
    schema: snapshot.value?.schema ?? [],
  };
  return true;
}

export function useAdminConfig() {
  const loaded = computed(() => snapshot.value !== null);
  const schema = computed(() => snapshot.value?.schema ?? []);
  const effective = computed(() => snapshot.value?.effective ?? {});
  const overrides = computed(() => snapshot.value?.overrides ?? {});
  const opsReadonly = computed(() => snapshot.value?.ops_readonly ?? {});

  async function load(opts: { force?: boolean; silent?: boolean } = {}): Promise<boolean> {
    // 合并同页多组件的并发首屏拉取；已有快照时 force 仍触发刷新。
    if (inFlightLoad && (!opts.force || !snapshot.value)) return inFlightLoad;
    const seq = ++loadSeq;
    const epoch = cacheEpoch;
    const sessionBefore = currentSessionIdentity();
    const isCurrent = () =>
      seq === loadSeq && epoch === cacheEpoch && sessionBefore === currentSessionIdentity();
    const showLoading = !opts.silent && !snapshot.value;
    if (showLoading) loading.value = true;
    loadError.value = "";
    const run = (async (): Promise<boolean> => {
      try {
        const res = await fetchAdminConfigSnapshot();
        if (!isCurrent()) return false;
        if (!res.ok) {
          loadError.value =
            res.status === 403
              ? t("common.error.adminRequired")
              : t("common.error.withStatus", { message: t("common.error.load"), status: res.status });
          if (snapshot.value !== null) stale.value = true;
          return false;
        }
        const data = (await res.json()) as Partial<ConfigSnapshot> | null;
        if (!isCurrent()) return false;
        if (!data || !isNonEmptyPlainObject(data.effective)) {
          loadError.value = t("common.error.load");
          if (snapshot.value !== null) stale.value = true;
          return false;
        }
        snapshot.value = {
          effective: data.effective,
          overrides:
            data.overrides && typeof data.overrides === "object" && !Array.isArray(data.overrides)
              ? data.overrides
              : {},
          ops_readonly:
            data.ops_readonly && typeof data.ops_readonly === "object" && !Array.isArray(data.ops_readonly)
              ? data.ops_readonly
              : {},
          schema: Array.isArray(data.schema) ? data.schema : [],
        };
        stale.value = false;
        loadError.value = "";
        return true;
      } catch (exc) {
        if (isCurrent()) {
          loadError.value = exc instanceof Error ? exc.message : t("common.error.load");
          if (snapshot.value !== null) stale.value = true;
        }
        return false;
      } finally {
        if (seq === loadSeq && epoch === cacheEpoch) {
          loading.value = false;
          inFlightLoad = null;
        }
      }
    })();
    inFlightLoad = run;
    return run;
  }

  async function _throwResponseError(res: Response): Promise<never> {
    const body = await res.json().catch(() => ({}));
    const detail = body.detail;
    const message =
      typeof detail === "string"
        ? detail
        : detail && typeof detail === "object" && "message" in detail
          ? String((detail as { message: unknown }).message)
          : t("common.error.withStatus", { message: t("common.error.save"), status: res.status });
    throw new Error(message);
  }

  async function _commitPatch(
    tag: string,
    send: () => Promise<Response>,
  ): Promise<SaveConfigResult> {
    const epoch = cacheEpoch;
    const sessionBefore = currentSessionIdentity();
    const mySeq = ++saveSeq;
    const isCurrent = () => epoch === cacheEpoch && sessionBefore === currentSessionIdentity();
    savingKey.value = tag;
    saveError.value = "";
    try {
      const res = await send();
      if (!isCurrent()) return { saved: false, refreshed: false, aborted: true };
      if (!res.ok) await _throwResponseError(res);
      const body = await res.json().catch(() => ({}));
      if (!isCurrent()) return { saved: false, refreshed: false, aborted: true };
      applyConfirmedPatch(body);
      const refreshed = await load({ force: true, silent: true });
      if (!isCurrent()) return { saved: true, refreshed: false, aborted: true };
      if (!refreshed && snapshot.value !== null) {
        stale.value = true;
      }
      return { saved: true, refreshed };
    } catch (exc) {
      if (!isCurrent()) return { saved: false, refreshed: false, aborted: true };
      saveError.value = exc instanceof Error ? exc.message : t("common.error.save");
      throw exc;
    } finally {
      if (mySeq === saveSeq && epoch === cacheEpoch) {
        savingKey.value = "";
      }
    }
  }

  async function save(key: string, value: unknown): Promise<SaveConfigResult> {
    return _commitPatch(key, () => patchAdminConfigValue(key, value));
  }

  async function saveMany(
    values: Record<string, unknown>,
    group?: AdminConfigGroup | null,
  ): Promise<SaveConfigResult> {
    return _commitPatch(group || "__batch__", () => patchAdminConfigBatch(values, group));
  }

  onMounted(() => {
    if (!snapshot.value && !inFlightLoad) void load();
  });

  return {
    snapshot,
    loaded,
    schema,
    effective,
    overrides,
    opsReadonly,
    loading,
    error: loadError,
    loadError,
    saveError,
    stale,
    savingKey,
    saving: computed(() => savingKey.value !== ""),
    load,
    save,
    saveMany,
  };
}
