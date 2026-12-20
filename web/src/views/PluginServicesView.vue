<script setup lang="ts">
import { ref } from "vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import MyPluginServices from "@/components/MyPluginServices.vue";
import { t } from "@/i18n";

const query = ref("");
</script>

<template>
  <main class="main plugin-services-page">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <h1>{{ t("portal.pluginServices.title") }}</h1>
        </div>
        <AtlasSearch v-model="query" :placeholder="t('portal.pluginServices.search')" />
      </div>
      <div class="wrap">
        <MyPluginServices :search="query" />
      </div>
    </div>
  </main>
</template>
