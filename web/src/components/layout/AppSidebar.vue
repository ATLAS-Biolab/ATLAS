<script setup lang="ts">
import { computed, onMounted, watch } from "vue";
import { useRoute } from "vue-router";
import { NAV_GROUPS } from "@/data/navigation";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasLogo from "@/components/AtlasLogo.vue";
import NotificationCenter from "@/components/NotificationCenter.vue";
import UserAvatarMenu from "@/components/UserAvatarMenu.vue";
import { useAppNavCollapsed } from "@/composables/useAppNavCollapsed";
import { useAssistantInsight } from "@/composables/useAssistantInsight";

const route = useRoute();
const activePage = computed(() => route.meta.page as string | undefined);
const { collapsed, toggleCollapsed } = useAppNavCollapsed();
const { hasUnread: hasUnreadAssistantNote, refresh: refreshAssistantNote } = useAssistantInsight();

onMounted(() => {
  if (activePage.value !== "assistant") void refreshAssistantNote();
});

watch(activePage, (page) => {
  if (page && page !== "assistant") void refreshAssistantNote();
});
</script>

<template>
  <aside class="side" :class="{ collapsed }">
    <RouterLink
      class="brand"
      to="/"
      :title="collapsed ? 'ATLAS' : undefined"
      :aria-label="t('portal.home.backHome')"
    >
      <AtlasLogo :size="collapsed ? 'sm' : 'md'" :mark="collapsed" />
    </RouterLink>

    <nav class="nav">
      <template v-for="section in NAV_GROUPS" :key="section.groupKey">
        <div v-if="!collapsed" class="nav-label">{{ t(section.groupKey) }}</div>
        <RouterLink
          v-for="item in section.items"
          :key="item.id"
          class="nav-item"
          :class="{ active: item.id === activePage }"
          :to="item.to"
          :aria-label="t(item.labelKey)"
          :data-tip="collapsed ? t(item.labelKey) : undefined"
        >
          <AtlasIcon :name="item.icon" />
          <span v-show="!collapsed" class="nav-item-label">{{ t(item.labelKey) }}</span>
          <span
            v-if="item.id === 'assistant' && hasUnreadAssistantNote && activePage !== 'assistant'"
            class="nav-unread-dot"
            :title="t('chat.assistant.insight.unreadHint')"
            aria-hidden="true"
          />
          <span v-else-if="item.badge && !collapsed" class="badge">{{ item.badge }}</span>
        </RouterLink>
      </template>
    </nav>

    <div class="side-foot">
      <div class="side-foot-row" :class="{ collapsed }">
        <UserAvatarMenu
          variant="sidebar"
          collapsible
          :collapsed="collapsed"
          @toggle-collapse="toggleCollapsed"
        >
          <NotificationCenter />
        </UserAvatarMenu>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.nav-unread-dot {
  flex: none;
  width: 6px;
  height: 6px;
  margin-left: auto;
  border-radius: 999px;
  background: var(--blue, #2f5bea);
}
.side.collapsed .nav-unread-dot {
  position: absolute;
  top: 7px;
  right: 7px;
  margin-left: 0;
}
</style>
