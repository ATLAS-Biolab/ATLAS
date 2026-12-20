<template>
  <div class="plugins-page-wrap">
    <div class="plugins-page" :class="{ embedded }">
      <header class="plugins-head">
        <h1 v-if="!embedded">{{ t("admin.routes.plugins") }}</h1>
        <AtlasSearch
          v-model="query"
          class="plugins-search"
          :placeholder="t('portal.pluginServices.search')"
        />
      </header>
      <PluginPacksPanel :search="query" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from "vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import PluginPacksPanel from "@/components/PluginPacksPanel.vue";
import { t } from "@/i18n";

defineProps<{ embedded?: boolean }>();

const query = ref("");
</script>

<style scoped>
.plugins-page-wrap {
  width: 100%;
}

.plugins-page {
  width: 100%;
  max-width: 680px;
  margin: 0 auto;
  padding: 6px 0 44px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.plugins-page.embedded {
  max-width: none;
  padding-top: 0;
}

.plugins-head {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.plugins-head h1 {
  margin: 0;
  font-size: 1.45rem;
  font-weight: 680;
  letter-spacing: -0.03em;
  line-height: 1.3;
  color: var(--ink);
}

.plugins-search {
  width: 100%;
  max-width: 100%;
}
</style>
