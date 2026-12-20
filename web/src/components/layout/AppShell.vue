<script setup lang="ts">
import { onMounted } from "vue";
import { useRouter } from "vue-router";
import AppSidebar from "./AppSidebar.vue";
import NotificationModal from "@/components/NotificationModal.vue";
import { useNotifications } from "@/composables/useNotifications";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const router = useRouter();

// 平台通知：门户内挂载即开始拉取（未登录时 composable 内部直接跳过）。
useNotifications();

onMounted(() => {
  if (auth.authSessionId) return;
  router.replace("/");
});
</script>

<template>
  <div class="app atlas-home">
    <AppSidebar />
    <RouterView v-slot="{ Component }">
      <Transition name="view" mode="out-in" :duration="{ enter: 200, leave: 150 }">
        <component :is="Component" />
      </Transition>
    </RouterView>
    <NotificationModal />
  </div>
</template>
