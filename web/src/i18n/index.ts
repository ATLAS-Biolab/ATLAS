import { computed, ref } from "vue";
import { createI18n } from "vue-i18n";
import zhCN from "@/locales/zh-CN.json";
import enUS from "@/locales/en-US.json";

const STORAGE_KEY = "atlas.ui.locale";

export type LocaleCode = "zh-CN" | "en-US";
export type LocalePreference = LocaleCode | "system";

export const SUPPORTED_LOCALES: LocaleCode[] = ["zh-CN", "en-US"];
export const DEFAULT_LOCALE: LocaleCode = "zh-CN";

// 测试环境缺 key 直接抛错，避免「静默回落 key 名」把缺失文案带进生产。
const strictMissing = Boolean(import.meta.env?.VITEST);

const i18n = createI18n({
  legacy: false,
  locale: DEFAULT_LOCALE,
  fallbackLocale: DEFAULT_LOCALE,
  messages: { "zh-CN": zhCN, "en-US": enUS },
  missingWarn: strictMissing,
  fallbackWarn: strictMissing,
  missing: strictMissing
    ? (targetLocale, key) => {
        throw new Error(`missing i18n key: ${key} (${targetLocale})`);
      }
    : undefined,
});

function isLocaleCode(raw: unknown): raw is LocaleCode {
  return raw === "zh-CN" || raw === "en-US";
}

function readPreference(): LocalePreference {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw === "system" || isLocaleCode(raw)) return raw;
    // 存了但取值非法（手改 / 旧版本残留）：回落默认 locale 而非跟随浏览器，
    // 避免非法值静默变成另一种语言。
    if (raw !== null) return DEFAULT_LOCALE;
  } catch {
    /* ignore */
  }
  return "system";
}

function writePreference(pref: LocalePreference) {
  try {
    localStorage.setItem(STORAGE_KEY, pref);
  } catch {
    /* ignore */
  }
}

/** 把 `system` 解析为具体 locale：匹配浏览器语言，无法匹配则回落默认。 */
export function resolvePreference(pref: LocalePreference): LocaleCode {
  if (isLocaleCode(pref)) return pref;
  const candidates = typeof navigator === "undefined" ? [] : navigator.languages || [navigator.language];
  for (const raw of candidates) {
    const tag = String(raw || "").toLowerCase();
    if (tag.startsWith("zh")) return "zh-CN";
    if (tag.startsWith("en")) return "en-US";
  }
  return DEFAULT_LOCALE;
}

const preference = ref<LocalePreference>(readPreference());

/** 当前生效 locale。组件内读它即建立响应式依赖。 */
export const locale = ref<LocaleCode>(resolvePreference(preference.value));

/**
 * 翻译入口。刻意不用 `useI18n()`：组件与测试用裸 `createApp` 挂载时无需 `app.use(i18n)`。
 * 读一次 `locale.value` 让渲染函数依赖 locale，切换语言必定触发重渲染。
 */
export function t(key: string, params?: Record<string, unknown>): string {
  void locale.value;
  if (params === undefined) return i18n.global.t(key as never);
  // 计数类文案约定用 `n`：带 `n` 时同时驱动复数分支（`单数 | 复数`），
  // 中文只写一支，vue-i18n 会回落到唯一分支。
  const count = params.n;
  if (typeof count === "number" && Number.isFinite(count)) {
    return i18n.global.t(key as never, params as never, { plural: count } as never);
  }
  return i18n.global.t(key as never, params as never);
}

/** key 是否存在。用于「后端 code → 字典」这类允许缺失的动态查表。 */
export function hasMessage(key: string): boolean {
  void locale.value;
  return i18n.global.te(key as never);
}

/**
 * 后端枚举值查表。字典未收录（新增状态、旧数据）时回落原值而非报错，
 * 与 `t()` 的「静态 key 必须存在」区分开。
 */
export function tEnum(prefix: string, value: string | null | undefined, fallback?: string): string {
  const raw = (value || "").trim();
  if (!raw) return fallback ?? "";
  const key = `${prefix}.${raw}`;
  return hasMessage(key) ? t(key) : (fallback ?? raw);
}

function applyLocale(next: LocaleCode) {
  locale.value = next;
  i18n.global.locale.value = next;
  if (typeof document !== "undefined") {
    document.documentElement.lang = next;
  }
}

let initialized = false;

export function initLocalePreferences() {
  if (initialized) return;
  initialized = true;
  applyLocale(resolvePreference(preference.value));
}

export function setLocalePreference(pref: LocalePreference) {
  preference.value = pref;
  writePreference(pref);
  applyLocale(resolvePreference(pref));
}

/** 语言名用各自语言书写，不参与翻译。 */
export const LOCALE_NAMES: Record<LocaleCode, string> = {
  "zh-CN": "简体中文",
  "en-US": "English",
};

export function localePreferenceOptions(): Array<{ value: LocalePreference; label: string }> {
  return [
    { value: "system", label: t("common.localeSystem") },
    ...SUPPORTED_LOCALES.map((code) => ({ value: code as LocalePreference, label: LOCALE_NAMES[code] })),
  ];
}

export function useLocalePreference() {
  if (!initialized) initLocalePreferences();
  return {
    preference,
    locale,
    effectiveLocale: computed(() => locale.value),
    setPreference: setLocalePreference,
  };
}

/** 仅供测试重置模块级状态。 */
export function __resetLocaleForTests() {
  initialized = false;
  preference.value = readPreference();
  applyLocale(resolvePreference(preference.value));
}

export default i18n;
