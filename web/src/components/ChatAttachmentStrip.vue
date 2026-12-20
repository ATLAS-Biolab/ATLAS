<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import { t } from "@/i18n";
import { splitDisplayFilename } from "@/lib/fileTypeIcon";
import { formatBytes } from "@/lib/formatNumber";
import { mintRawUrlGet, RawUrlMintError } from "@/lib/workspaceRawUrl";
import { useAuthStore } from "@/stores/auth";

/** Unified attachment metadata projected onto `DisplayMessage.data.attachments`. */
export interface MessageAttachment {
  path?: string;
  /** Present on frozen snapshots; resolves via `/api/snapshots/{id}/attachments/{resource_id}`. */
  resource_id?: string;
  name?: string;
  display_name?: string | null;
  mime_type?: string;
  size?: number;
  byte_size?: number;
  kind?: "image" | "file";
  /** SHA-256 hex digest pinned at send time; prevents showing a replaced same-name file. */
  sha256?: string | null;
}

type FailureReason = "unavailable" | "modified";

const props = defineProps<{
  attachments: MessageAttachment[];
  projectId?: string | null;
  sessionId?: string | null;
  /** Overrides workspace raw-URL minting (used by frozen snapshots). */
  resolveUrl?: ((resourceId: string) => Promise<string>) | null;
}>();

const emit = defineEmits<{
  "open-file": [path: string];
}>();

const auth = useAuthStore();
const urls = ref<Record<string, string>>({});
const failed = ref<Record<string, FailureReason>>({});
let disposed = false;

function itemKey(item: MessageAttachment): string {
  if (item.resource_id) return item.resource_id;
  if (item.path) return item.sha256 ? `${item.path}#${item.sha256}` : item.path;
  return item.name || "";
}

function isImage(item: MessageAttachment): boolean {
  if (item.kind === "image") return true;
  if (item.kind === "file") return false;
  return Boolean(item.mime_type?.toLowerCase().startsWith("image/"));
}

function label(item: MessageAttachment): string {
  if (item.name) return item.name;
  if (item.display_name) return item.display_name;
  if (item.path) return item.path.split("/").pop() || item.path;
  return isImage(item) ? t("chat.composer.attachment.image") : "file";
}

function tileTitle(item: MessageAttachment): string {
  const key = itemKey(item);
  if (failed.value[key] === "modified") {
    return t("chat.composer.attachment.modifiedTooltip", { path: item.path || label(item) });
  }
  return item.path || label(item);
}

function fallbackText(key: string): string {
  const reason = failed.value[key];
  if (reason === "modified") return t("chat.composer.attachment.modified");
  if (reason === "unavailable") return t("chat.composer.attachment.unavailable");
  return "…";
}

function byteSize(item: MessageAttachment): number {
  return Number(item.size ?? item.byte_size ?? 0);
}

const imageItems = computed(() => props.attachments.filter(isImage));
const fileItems = computed(() => props.attachments.filter((item) => !isImage(item)));

watch(
  () =>
    [
      props.attachments.map((item) => itemKey(item)).join(","),
      props.projectId ?? "",
      props.sessionId ?? "",
    ].join("|"),
  async () => {
    failed.value = {};
    for (const item of props.attachments) {
      if (!isImage(item)) continue;
      const key = itemKey(item);
      if (!key || urls.value[key]) continue;
      try {
        let url: string;
        if (props.resolveUrl && item.resource_id) {
          url = await props.resolveUrl(item.resource_id);
        } else if (item.path && auth.authSessionId) {
          url = await mintRawUrlGet({
            path: item.path,
            projectId: props.projectId,
            sessionId: props.sessionId,
            authToken: auth.authSessionId,
            expectedSha256: item.sha256,
          });
        } else {
          throw new Error("missing attachment source");
        }
        if (disposed) return;
        urls.value = { ...urls.value, [key]: url };
      } catch (err) {
        if (disposed) return;
        const reason: FailureReason =
          err instanceof RawUrlMintError && (err.status === 409 || err.code === "file_modified")
            ? "modified"
            : "unavailable";
        failed.value = { ...failed.value, [key]: reason };
      }
    }
  },
  { immediate: true },
);

onUnmounted(() => {
  disposed = true;
});

async function open(item: MessageAttachment): Promise<void> {
  if (props.resolveUrl && item.resource_id) {
    try {
      const url = urls.value[itemKey(item)] || (await props.resolveUrl(item.resource_id));
      if (url) window.open(url, "_blank", "noopener");
    } catch {
      markFailed(itemKey(item));
    }
    return;
  }
  if (item.path) {
    emit("open-file", item.path);
    return;
  }
  const url = urls.value[itemKey(item)];
  if (url) window.open(url, "_blank", "noopener");
}

function markFailed(key: string, reason: FailureReason = "unavailable"): void {
  if (!key) return;
  failed.value = { ...failed.value, [key]: reason };
}
</script>

<template>
  <div class="attachment-stack">
    <div v-if="imageItems.length" class="attachment-grid attachment-grid--images">
      <button
        v-for="item in imageItems"
        :key="itemKey(item)"
        type="button"
        class="attachment-tile"
        :class="{
          'attachment-tile--failed': Boolean(failed[itemKey(item)]),
          'attachment-tile--modified': failed[itemKey(item)] === 'modified',
        }"
        :title="tileTitle(item)"
        :disabled="!item.path && !urls[itemKey(item)]"
        @click="open(item)"
      >
        <img
          v-if="urls[itemKey(item)] && !failed[itemKey(item)]"
          class="attachment-img"
          :src="urls[itemKey(item)]"
          :alt="label(item)"
          loading="lazy"
          @error="markFailed(itemKey(item))"
        />
        <span v-else class="attachment-fallback">
          {{ fallbackText(itemKey(item)) }}
        </span>
      </button>
    </div>
    <div v-if="fileItems.length" class="attachment-grid attachment-grid--files">
      <button
        v-for="item in fileItems"
        :key="itemKey(item)"
        type="button"
        class="attachment-card"
        :title="item.path || label(item)"
        @click="open(item)"
      >
        <span class="attachment-card-icon" aria-hidden="true">
          <FileTypeGlyph :filename="label(item)" size="lg" />
        </span>
        <span class="attachment-card-meta">
          <span class="attachment-card-name">
            <span class="attachment-card-stem">{{ splitDisplayFilename(label(item)).stem }}</span><span v-if="splitDisplayFilename(label(item)).ext" class="attachment-card-ext">{{ splitDisplayFilename(label(item)).ext }}</span>
          </span>
          <span v-if="byteSize(item) > 0" class="attachment-card-size">
            {{ formatBytes(byteSize(item)) }}
          </span>
        </span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.attachment-stack {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 8px;
  max-width: 100%;
  margin-bottom: 4px;
}

.attachment-grid {
  max-width: 100%;
}

.attachment-grid--images {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: flex-end;
  gap: 8px;
}

.attachment-grid--files {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 8px;
}

.attachment-tile {
  flex: none;
  height: 116px;
  min-width: 72px;
  max-width: 184px;
  box-sizing: border-box;
  padding: 0;
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--line, rgba(15, 23, 42, 0.09));
  border-radius: 14px;
  background: var(--bg, #ffffff);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05);
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.attachment-tile:hover:not(:disabled) {
  border-color: var(--line-strong, rgba(15, 23, 42, 0.18));
  box-shadow: 0 3px 10px rgba(15, 23, 42, 0.08);
}

.attachment-tile:disabled {
  cursor: default;
}

.attachment-tile--failed {
  width: 116px;
  border-style: dashed;
}

.attachment-tile--modified {
  border-color: var(--warning, rgba(217, 119, 6, 0.45));
}

.attachment-img {
  display: block;
  height: 100%;
  width: auto;
  max-width: 100%;
  object-fit: cover;
}

.attachment-fallback {
  font-size: 12px;
  color: var(--text-muted, #888);
  padding: 0 8px;
  text-align: center;
  line-height: 1.35;
}

.attachment-card {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 12px;
  width: 320px;
  max-width: 100%;
  height: 64px;
  box-sizing: border-box;
  padding: 0 16px 0 13px;
  border: 1px solid var(--line, rgba(15, 23, 42, 0.09));
  border-radius: 14px;
  background: var(--bg, #ffffff);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05);
  color: var(--ink);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background 0.15s ease;
}

.attachment-card:hover {
  border-color: var(--line-strong, rgba(15, 23, 42, 0.18));
  box-shadow: 0 3px 10px rgba(15, 23, 42, 0.08);
}

:global([data-theme="dark"]) .attachment-tile,
:global([data-theme="dark"]) .attachment-card {
  background: var(--surface, #1f2023);
  border-color: rgba(255, 255, 255, 0.09);
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.18);
}

:global([data-theme="dark"]) .attachment-tile:hover:not(:disabled),
:global([data-theme="dark"]) .attachment-card:hover {
  border-color: rgba(255, 255, 255, 0.16);
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.24);
}

.attachment-card-icon {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 38px;
  height: 38px;
  pointer-events: none;
}

.attachment-card-meta {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
  gap: 2px;
}

.attachment-card-name {
  display: flex;
  align-items: baseline;
  min-width: 0;
  max-width: 100%;
  font-size: 14px;
  font-weight: 500;
  line-height: 20px;
}

.attachment-card-stem {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-card-ext {
  flex: none;
  white-space: nowrap;
}

.attachment-card-size {
  font-size: 12px;
  color: var(--muted, #6b7280);
  line-height: 16px;
}
</style>
