<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import AtlasLogo from "@/components/AtlasLogo.vue";
import AppSidebar from "@/components/layout/AppSidebar.vue";
import { t } from "@/i18n";
import { useAuthStore } from "@/stores/auth";
import type { SnapshotGuestLinks } from "@/types/snapshot";
import SnapshotView from "./SnapshotView.vue";

/** 公开快照链接 ``/s/:token``：持链接即可查看；未登录时换成访客外壳并引导登录/注册。 */
const auth = useAuthStore();
const route = useRoute();

const guestLinks = computed<SnapshotGuestLinks | null>(() => {
  if (auth.authSessionId) return null;
  const next = route.fullPath;
  return {
    login: { path: "/login", query: { next } },
    register: { path: "/login", query: { next, mode: "register" } },
  };
});
</script>

<template>
  <div class="app atlas-home" :class="{ 'snapshot-guest': guestLinks }">
    <AppSidebar v-if="!guestLinks" />
    <aside v-else class="side guest-side">
      <RouterLink class="brand" :to="guestLinks.login">
        <AtlasLogo size="md" />
      </RouterLink>
      <div class="guest-spacer" />
      <section class="guest-card">
        <h2 class="guest-card-title">{{ t("snapshots.guest.cardTitle") }}</h2>
        <p class="guest-card-body">{{ t("snapshots.guest.cardBody") }}</p>
        <RouterLink class="guest-card-btn" :to="guestLinks.login">
          {{ t("snapshots.guest.login") }}
        </RouterLink>
      </section>
    </aside>
    <SnapshotView :guest="guestLinks" />
  </div>
</template>

<style scoped>
.guest-spacer {
  flex: 1;
}

.guest-card {
  margin: 12px;
  padding: 14px;
  border-radius: var(--r-md, 10px);
  border: 1px solid var(--line);
  background: var(--bg);
  display: grid;
  gap: 8px;
}

.guest-card-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--ink);
}

.guest-card-body {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--muted);
}

.guest-card-btn {
  justify-self: start;
  margin-top: 4px;
  display: inline-flex;
  align-items: center;
  height: 30px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid var(--line-2);
  background: var(--bg);
  color: var(--ink);
  font-size: 12.5px;
  font-weight: 600;
  text-decoration: none;
}

.guest-card-btn:hover {
  background: var(--surface-2);
}

@media (max-width: 900px) {
  .atlas-home.snapshot-guest {
    grid-template-columns: minmax(0, 1fr);
  }

  .guest-side {
    display: none;
  }
}
</style>
