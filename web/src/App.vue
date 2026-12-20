<template>
  <IconSprite />
  <AtlasToastHost />
  <SessionConflictDialog
    :open="dialogOpen"
    :kind="dialogKind"
    :message="dialogMessage"
    @confirm="onConflictConfirm"
  />
  <router-view />
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useRouter } from "vue-router";
import IconSprite from "./components/common/IconSprite.vue";
import AtlasToastHost from "./components/feedback/AtlasToastHost.vue";
import SessionConflictDialog from "./components/SessionConflictDialog.vue";
import { useUserEvents } from "./composables/useUserEvents";
import {
  safeNextPath,
  sessionConflictKind,
  type SessionConflictKind,
} from "./lib/sessionAuth";
import { useAuthStore } from "./stores/auth";
import { useChatStore } from "./stores/chat";

const auth = useAuthStore();
const chat = useChatStore();
const router = useRouter();
useUserEvents();

const dialogOpen = computed(() => Boolean(auth.revokeNotice));

const dialogKind = computed<SessionConflictKind>(() =>
  sessionConflictKind(auth.revokeNotice?.reason),
);

const dialogMessage = computed(() => auth.revokeNotice?.message || null);

function onConflictConfirm() {
  if (!auth.revokeNotice) return;
  const next = safeNextPath(router.currentRoute.value.fullPath);
  auth.clearRevokeNotice();
  auth.clear();
  chat.clearChatId({ forgetStored: true });
  void router.push(next ? { path: "/login", query: { next } } : { path: "/" });
}
</script>
