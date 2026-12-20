<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import {
  markNotificationRead,
  refreshNotificationSummary,
  useNotificationState,
} from "@/composables/useNotifications";
import { t, tEnum } from "@/i18n";
import { formatDate } from "@/lib/formatTime";
import { isSafeImageUrl } from "@/lib/notificationList";

const { store, currentModal, isPreview } = useNotificationState();

const dialogRef = ref<HTMLElement | null>(null);
const busy = ref(false);
const errorMsg = ref("");

const formattedDate = computed(() => {
  const raw = currentModal.value?.created_at;
  if (!raw) return "";
  return formatDate(raw, { year: "numeric", month: "long", day: "numeric" });
});

const categoryLabel = computed(() => {
  const cat = currentModal.value?.category;
  return cat ? tEnum("admin.notifications.category", cat) : "";
});

const safeCoverUrl = computed(() => {
  const raw = currentModal.value?.cover_image_url;
  return isSafeImageUrl(raw) ? raw!.trim() : null;
});

function onKeydown(event: KeyboardEvent) {
  if (document.querySelector(".svg-lightbox")) return;
  if (event.key === "Escape" && currentModal.value && !busy.value) {
    event.preventDefault();
    void onClose();
  }
}

watch(
  () => Boolean(currentModal.value),
  async (open) => {
    if (open) {
      window.addEventListener("keydown", onKeydown);
      await nextTick();
      dialogRef.value?.focus();
    } else {
      window.removeEventListener("keydown", onKeydown);
      errorMsg.value = "";
      busy.value = false;
    }
  },
  { immediate: true },
);

async function markViewed(id: string, preview: boolean) {
  const result = await markNotificationRead(id, { keepModal: !preview });
  if (result === "not_found") {
    if (preview && store.previewItem?.id === id) store.setPreview(null);
    void refreshNotificationSummary({ silent: true });
    return;
  }
  if (result === "ok" && preview && store.previewItem?.id === id) {
    store.previewItem.read = true;
  }
}

watch(
  () => [currentModal.value?.id, isPreview.value] as const,
  ([id, preview]) => {
    errorMsg.value = "";
    if (!id || !currentModal.value || currentModal.value.id !== id) return;
    // 公告完整展示在弹窗中即视为已阅读，不必等待点击「我知道了」。
    if (preview) {
      if (currentModal.value.read === false) void markViewed(id, true);
      return;
    }
    if (store.sessionReadId !== id) {
      void markViewed(id, false);
    }
  },
  { immediate: true },
);

onUnmounted(() => {
  window.removeEventListener("keydown", onKeydown);
});

async function onClose() {
  const item = currentModal.value;
  if (!item || busy.value) return;
  errorMsg.value = "";

  if (isPreview.value) {
    if (item.read === false) {
      busy.value = true;
      try {
        const result = await markNotificationRead(item.id);
        if (result === "not_found") void refreshNotificationSummary({ silent: true });
      } finally {
        busy.value = false;
      }
    }
    store.setPreview(null);
    return;
  }

  if (store.sessionReadId === item.id) {
    store.clearModal();
    return;
  }

  busy.value = true;
  try {
    const result = await markNotificationRead(item.id);
    if (result === "error") {
      errorMsg.value = t("notification.actionFailed");
    } else if (result === "not_found") {
      void refreshNotificationSummary({ silent: true });
    }
  } finally {
    busy.value = false;
  }
}

function onBodyClick(event: MouseEvent) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
  const target = event.target instanceof HTMLElement ? event.target : null;
  if (target?.closest("a.md-app-link")) {
    void onClose();
  }
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="currentModal"
      class="ntf-overlay"
      role="presentation"
      @mousedown.self="onClose"
    >
      <div
        ref="dialogRef"
        class="ntf-modal"
        role="dialog"
        aria-modal="true"
        tabindex="-1"
        :aria-label="t('notification.dialogLabel')"
      >
        <header class="ntf-head">
          <div class="ntf-head-main">
            <h2 class="ntf-title">{{ currentModal.title }}</h2>
            <div v-if="formattedDate || categoryLabel" class="ntf-meta-row">
              <span v-if="formattedDate" class="ntf-date">{{ formattedDate }}</span>
              <span v-if="categoryLabel" class="ntf-cat">{{ categoryLabel }}</span>
            </div>
          </div>
          <button
            type="button"
            class="ntf-close"
            :aria-label="t('common.close')"
            :disabled="busy"
            @click="onClose"
          >
            <AtlasIcon name="i-x" size="sm" />
          </button>
        </header>

        <div class="ntf-body" @click="onBodyClick">
          <MarkdownMessage
            :content="currentModal.content"
            :interactive="false"
            :allow-app-links="true"
            class="ntf-md"
          />
          <div v-if="safeCoverUrl" class="ntf-cover">
            <img :src="safeCoverUrl" alt="" />
          </div>
          <p v-if="errorMsg" class="ntf-error" role="alert">{{ errorMsg }}</p>
        </div>

        <footer class="ntf-foot">
          <div class="ntf-foot-spacer" />
          <button
            type="button"
            class="atlas-btn atlas-btn-primary ntf-primary-btn"
            :disabled="busy"
            @click="onClose"
          >
            {{ isPreview ? t("common.close") : t("notification.gotIt") }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ntf-overlay {
  position: fixed;
  inset: 0;
  background: rgb(0 0 0 / 50%);
  backdrop-filter: blur(2px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1100;
  padding: 20px;
  box-sizing: border-box;
}

.ntf-modal {
  position: relative;
  width: min(640px, 92vw);
  height: min(560px, 82vh);
  display: flex;
  flex-direction: column;
  background: var(--bg, #fff);
  color: var(--ink, #111);
  border: 1px solid var(--line, rgb(0 0 0 / 8%));
  border-radius: 16px;
  padding: 28px 32px 24px;
  box-shadow: var(--shadow-lg, 0 24px 60px rgb(0 0 0 / 22%));
  box-sizing: border-box;
  outline: none;
}

.ntf-modal:focus,
.ntf-modal:focus-visible {
  outline: none;
  border-radius: 16px;
  box-shadow: var(--shadow-lg, 0 24px 60px rgb(0 0 0 / 22%));
}

.ntf-head {
  flex: none;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.ntf-head-main {
  min-width: 0;
  flex: 1;
}

.ntf-title {
  margin: 0;
  font-size: 1.5rem;
  font-weight: 680;
  line-height: 1.3;
  letter-spacing: -0.025em;
  color: var(--ink);
  word-break: break-word;
}

.ntf-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-top: 8px;
  font-size: 0.84rem;
  color: var(--muted);
}

.ntf-close {
  flex: none;
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  margin: -4px -8px 0 0;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.ntf-close:hover:not(:disabled) {
  background: var(--surface-2);
  color: var(--ink);
}

.ntf-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 18px;
  padding-right: 2px;
}

.ntf-md {
  font-size: 0.94rem;
  line-height: 1.7;
  color: var(--ink-2, var(--ink));
}

.ntf-md :deep(p:first-child) {
  margin-top: 0;
}

.ntf-md :deep(p:last-child) {
  margin-bottom: 0;
}

.ntf-cover {
  margin-top: 18px;
  border-radius: 12px;
  border: 1px solid var(--line, rgb(0 0 0 / 10%));
  overflow: hidden;
  background: var(--surface-2, #f8f9fa);
}

.ntf-cover img {
  display: block;
  width: 100%;
  max-height: 260px;
  object-fit: cover;
}

.ntf-error {
  margin: 12px 0 0;
  font-size: 0.82rem;
  color: var(--err, #dc2626);
}

.ntf-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 20px;
}

.ntf-foot-spacer {
  flex: 1;
}

.ntf-primary-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 8px 18px;
}
</style>
