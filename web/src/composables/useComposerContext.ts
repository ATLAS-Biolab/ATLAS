import { computed, ref, watch, type ComputedRef, type Ref } from "vue";
import type { ResourceKind } from "@/composables/useResourceCatalog";

// —— Types matching contracts/composer/*.schema.json ——
// icon_url 仅前端 chip 展示，serialize() 不得写入 WS。
// resource_kind 可进 composer_mention，供消息气泡还原图标，不注入 LLM。

export type MentionKind = "workspace_path" | "resource" | "agent_profile";
export type MentionScopeType = "user" | "public";

export interface ComposerMention {
  kind: MentionKind;
  id: string;
  label: string;
  slug?: string;
  /** `@` MCP / 官方插件为 invoke（挂载工具）；其它资源默认 cite。 */
  intent?: "cite" | "invoke";
  scope_type?: MentionScopeType;
  origin?: "local" | "system";
  range?: { start: number; end: number };
  /** 官方插件包图标（需鉴权 fetch）；不进 WS query。 */
  icon_url?: string;
  /** 消息气泡 chip 回退图标；可进 composer_mention，不注入 LLM。 */
  resource_kind?: ResourceKind;
}

export interface SlashCommandInvocation {
  name: string;
  args: string[];
  raw: string;
}

export interface ComposerContext {
  mentions: ComposerMention[];
  slash_command: SlashCommandInvocation | null;
}

export interface UseComposerContext {
  mentions: Ref<ComposerMention[]>;
  slashCommand: Ref<SlashCommandInvocation | null>;
  hasMentions: ComputedRef<boolean>;
  addMention: (mention: ComposerMention) => void;
  removeMention: (id: string) => void;
  setSlashCommand: (cmd: SlashCommandInvocation | null) => void;
  clear: () => void;
  serialize: () => ComposerContext;
}

/**
 * Manages the composer's structured context: `@` mentions and a `/` slash command.
 *
 * The serialized shape conforms to contracts/composer/composer_context.schema.json
 * and is sent alongside the WS `query` payload.
 * `sessionKey` 变化时清空草稿 mention：ChatPanel 跨会话复用，不能把 @ chip 带到下一会话。
 */
export function useComposerContext(sessionKey?: () => string | null | undefined): UseComposerContext {
  const mentions = ref<ComposerMention[]>([]);
  const slashCommand = ref<SlashCommandInvocation | null>(null);

  const hasMentions = computed(() => mentions.value.length > 0);

  function addMention(mention: ComposerMention): void {
    // De-duplicate by id — re-selecting an existing mention is a no-op.
    if (mentions.value.some((m) => m.id === mention.id)) return;
    mentions.value = [...mentions.value, mention];
  }

  function removeMention(id: string): void {
    mentions.value = mentions.value.filter((m) => m.id !== id);
  }

  function setSlashCommand(cmd: SlashCommandInvocation | null): void {
    slashCommand.value = cmd;
  }

  function clear(): void {
    mentions.value = [];
    slashCommand.value = null;
  }

  function serialize(): ComposerContext {
    return {
      mentions: mentions.value.map((m) => {
        const out: ComposerMention = {
          kind: m.kind,
          id: m.id,
          label: m.label,
        };
        if (m.slug) out.slug = m.slug;
        if (m.intent) out.intent = m.intent;
        if (m.range) out.range = { start: m.range.start, end: m.range.end };
        if (m.resource_kind) out.resource_kind = m.resource_kind;
        return out;
      }),
      slash_command: slashCommand.value
        ? {
            name: slashCommand.value.name,
            args: [...slashCommand.value.args],
            raw: slashCommand.value.raw,
          }
        : null,
    };
  }

  if (sessionKey) {
    watch(sessionKey, (_next, previous) => {
      if (previous === undefined) return;
      clear();
    });
  }

  return {
    mentions,
    slashCommand,
    hasMentions,
    addMention,
    removeMention,
    setSlashCommand,
    clear,
    serialize,
  };
}
