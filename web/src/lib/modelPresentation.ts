import { hasMessage, t } from "@/i18n";
import { compareText } from "@/lib/formatNumber";

export interface ModelFamily {
  id: string;
  label: string;
  logo: string;
}

interface FamilyRule extends ModelFamily {
  test: RegExp;
}

/** 按模型产品名前缀归类，不按接入供应商。DeepSeek 走方舟或自定义端点时仍归 DeepSeek。 */
const FAMILIES: FamilyRule[] = [
  { id: "deepseek", label: "DeepSeek", logo: "/model-logos/deepseek.svg", test: /deepseek/i },
  { id: "kimi", label: "Kimi", logo: "/model-logos/kimi.svg", test: /^kimi/i },
  { id: "qwen", label: "Qwen", logo: "/model-logos/qwen.svg", test: /^qwen/i },
  { id: "doubao", label: "Doubao", logo: "/model-logos/doubao.svg", test: /^doubao/i },
  { id: "claude", label: "Claude", logo: "/model-logos/claude.svg", test: /^claude|^vertex-claude/i },
  { id: "openai", label: "OpenAI", logo: "/model-logos/openai.svg", test: /^gpt|^o[134]\b|^vertex-gpt/i },
  { id: "gemini", label: "Gemini", logo: "/model-logos/gemini.svg", test: /^gemini|^vertex-gemini/i },
  { id: "mimo", label: "MiMo", logo: "/model-logos/mimo.svg", test: /^mimo/i },
  { id: "hunyuan", label: "Hunyuan", logo: "/model-logos/hunyuan.svg", test: /^hy\d|^hunyuan/i },
  { id: "minimax", label: "MiniMax", logo: "/model-logos/minimax.svg", test: /^minimax/i },
];

const FAMILY_ORDER = FAMILIES.map((family) => family.id);

function stripPersonalPrefix(modelId: string): string {
  if (!modelId.startsWith("personal:")) return modelId;
  const rest = modelId.slice("personal:".length);
  const customMatch = /^custom-openai:[^:]+:(.+)$/.exec(rest);
  return customMatch ? customMatch[1] : rest;
}

export function familyForModel(model: {
  id: string;
  model_id?: string;
  display_name: string;
}): ModelFamily {
  const name = model.display_name || "";
  const id = stripPersonalPrefix(model.model_id || model.id || "");
  for (const family of FAMILIES) {
    if (family.test.test(name) || family.test.test(id)) {
      return { id: family.id, label: family.label, logo: family.logo };
    }
  }
  const token = (name || id).split(/[\s-]/)[0] || id || "model";
  return { id: token.toLowerCase(), label: token, logo: "" };
}

export function groupModelsByFamily<
  T extends { id: string; model_id?: string; display_name: string },
>(models: T[]) {
  const groups = new Map<string, { family: ModelFamily; list: T[] }>();
  for (const model of models) {
    const family = familyForModel(model);
    const existing = groups.get(family.id);
    if (existing) existing.list.push(model);
    else groups.set(family.id, { family, list: [model] });
  }
  return [...groups.values()].sort((a, b) => {
    const ai = FAMILY_ORDER.indexOf(a.family.id);
    const bi = FAMILY_ORDER.indexOf(b.family.id);
    if (ai === -1 && bi === -1) return compareText(a.family.label, b.family.label);
    if (ai === -1) return 1;
    if (bi === -1) return -1;
    return ai - bi;
  });
}

export function modelDescription(modelId: string): string {
  const normalized = stripPersonalPrefix(modelId);
  const candidates = normalized.startsWith("vertex-")
    ? [normalized, normalized.slice("vertex-".length)]
    : [normalized];
  for (const candidate of candidates) {
    const key = `models.desc.${candidate.replaceAll(".", "_")}`;
    if (hasMessage(key)) return t(key);
  }
  return "";
}
