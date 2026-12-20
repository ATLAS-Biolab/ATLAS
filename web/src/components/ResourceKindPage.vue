<script setup lang="ts">
import { computed, onMounted } from "vue";
import { useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { type ResourceKind, useResourceCatalog } from "@/composables/useResourceCatalog";
import { t, tEnum } from "@/i18n";

const props = defineProps<{
  kind: ResourceKind;
  title: string;
  description: string;
  cardIcon: string;
  emptyHint: string;
}>();

const router = useRouter();
const { resources, loading, error, fetchResources } = useResourceCatalog();

const items = computed(() => resources.value.filter((r) => r.kind === props.kind));
const enabledCount = computed(() => items.value.filter((r) => r.enabled).length);

const HEALTH_TAG: Record<string, string> = {
  ok: "ok",
  degraded: "warn",
  error: "err",
  unknown: "",
};
function healthLabel(status: string): string {
  return tEnum("enums.health", status);
}

onMounted(() => {
  void fetchResources({ kind: props.kind });
});

function manage() {
  // Full CRUD lives in the workspace resource center.
  void router.push("/agent");
}
</script>

<template>
  <main class="main">
    <header class="topbar">
      <div class="spacer" />
      <button class="btn" @click="fetchResources({ kind })">
        <AtlasIcon name="i-refresh" size="sm" /> {{ t("common.refresh") }}
      </button>
      <button class="btn primary" @click="manage">
        <AtlasIcon name="i-sliders" size="sm" /> {{ t("resources.manageInWorkspace") }}
      </button>
    </header>

    <div class="scroll">
      <div class="pagehead">
        <h1>{{ title }}</h1>
        <p>{{ description }}</p>
        <div class="minirow">
          <div class="m">
            <div class="v">{{ items.length }}</div>
            <div class="l">{{ t("resources.configured") }}</div>
          </div>
          <div class="m">
            <div class="v">{{ enabledCount }}</div>
            <div class="l">{{ t("common.enabled") }}</div>
          </div>
        </div>
      </div>

      <div class="wrap">
        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading" class="state">{{ t("common.loading") }}</div>
        <div v-else-if="!items.length" class="state">
          <AtlasIcon :name="cardIcon" />
          <div>{{ emptyHint }}</div>
          <button class="btn primary" @click="manage">{{ t("resources.goToWorkspace") }}</button>
        </div>

        <div v-else class="cardgrid">
          <article v-for="res in items" :key="res.id" class="skill-card">
            <div class="sk-top">
              <div class="sk-ic" :class="{ g: !res.enabled }">
                <AtlasIcon :name="cardIcon" />
              </div>
              <div class="grow">
                <h3>{{ res.name }}</h3>
                <div class="mono" style="font-size: 11px; color: var(--muted-2)">{{ res.slug }}</div>
              </div>
              <span class="status" :class="res.enabled ? 'ok' : 'queue'">
                <span class="dot" :class="res.enabled ? 'ok' : ''" />
                {{ res.enabled ? t("common.enable") : t("common.disable") }}
              </span>
            </div>
            <div class="sk-desc">
              {{ res.health_message || t("resources.noDescription") }}
            </div>
            <div class="sk-foot">
              <span v-if="HEALTH_TAG[res.health_status]" class="tag" :class="HEALTH_TAG[res.health_status]">
                {{ healthLabel(res.health_status) }}
              </span>
              <span v-for="tag in res.tags.slice(0, 3)" :key="tag" class="tag">{{ tag }}</span>
              <div class="spacer" />
              <span v-if="res.version" class="mono">v{{ res.version }}</span>
            </div>
          </article>
        </div>
      </div>
    </div>
  </main>
</template>
