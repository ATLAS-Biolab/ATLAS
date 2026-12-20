<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import AtlasSearch from "@/components/common/AtlasSearch.vue";
import ResourceCatalogCard from "@/components/ResourceCatalogCard.vue";
import { apiFetch } from "@/api/client";
import { type ResourceBinding, useResourceCatalog } from "@/composables/useResourceCatalog";
import { t, tEnum } from "@/i18n";
import { RESOURCE_CATEGORY_ORDER, isKnownResourceCategory } from "@/lib/resourceCategoryIcon";

type ResourceTab = "database" | "compute" | "packages";

interface RuntimePackageCard {
  name: string;
  display_name: string;
  group: string;
  category: string;
  summary: string;
  doc_url: string;
}

const databaseCatalog = useResourceCatalog();
const computeCatalog = useResourceCatalog();
const activeTab = ref<ResourceTab>("database");
const query = ref("");
const packages = ref<RuntimePackageCard[]>([]);
const packageCategories = ref<{ id: string; title: string }[]>([]);
const packageLoading = ref(false);
const packageError = ref("");

const resources = computed(() =>
  activeTab.value === "compute" ? computeCatalog.resources.value : databaseCatalog.resources.value,
);
const loading = computed(() => {
  if (searching.value) {
    return databaseCatalog.loading.value || computeCatalog.loading.value || packageLoading.value;
  }
  if (activeTab.value === "packages") return packageLoading.value;
  return activeTab.value === "compute" ? computeCatalog.loading.value : databaseCatalog.loading.value;
});
const error = computed(() => {
  if (searching.value) {
    if (searchGroups.value.length) return "";
    return databaseCatalog.error.value || computeCatalog.error.value || packageError.value;
  }
  if (activeTab.value === "packages") return packageError.value;
  return activeTab.value === "compute" ? computeCatalog.error.value : databaseCatalog.error.value;
});

function categoryOf(res: ResourceBinding): string {
  const raw = String(res.category ?? "").trim();
  return isKnownResourceCategory(raw) ? raw : "other";
}

function descriptionOf(res: ResourceBinding): string {
  return res.description || t("resources.noDescription");
}

function docUrlOf(res: ResourceBinding): string {
  return res.doc_url ?? "";
}

const needle = computed(() => query.value.trim().toLowerCase());
const searching = computed(() => needle.value.length > 0);

function resourceMatches(res: ResourceBinding, term: string) {
  return [res.name, res.slug, descriptionOf(res)].join(" ").toLowerCase().includes(term);
}

function packageMatches(item: RuntimePackageCard, term: string) {
  return [item.display_name, item.name, item.summary].join(" ").toLowerCase().includes(term);
}

function resourceSections(list: ResourceBinding[]) {
  const groups = new Map<string, ResourceBinding[]>();
  for (const res of list) {
    const key = categoryOf(res);
    const bucket = groups.get(key) || [];
    bucket.push(res);
    groups.set(key, bucket);
  }
  return RESOURCE_CATEGORY_ORDER.filter((key) => groups.has(key)).map((key) => ({
    key,
    items: groups.get(key) || [],
  }));
}

function packageSectionsOf(list: RuntimePackageCard[]) {
  const groups = new Map<string, RuntimePackageCard[]>();
  for (const item of list) {
    const key = item.category || "other";
    const bucket = groups.get(key) || [];
    bucket.push(item);
    groups.set(key, bucket);
  }
  const titles = new Map(packageCategories.value.map((item) => [item.id, item.title]));
  const known = [...titles.keys()].filter((key) => groups.has(key));
  const extra = [...groups.keys()].filter((key) => !titles.has(key));
  return [...known, ...extra].map((key) => ({
    key,
    title: titles.get(key) || tEnum("enums.category", key),
    items: groups.get(key) || [],
  }));
}

function visibleResources(list: ResourceBinding[], tab: ResourceTab) {
  if (!searching.value) return activeTab.value === tab ? list : [];
  return list.filter((res) => resourceMatches(res, needle.value));
}

const databaseSections = computed(() =>
  resourceSections(visibleResources(databaseCatalog.resources.value, "database")),
);
const computeSections = computed(() =>
  resourceSections(visibleResources(computeCatalog.resources.value, "compute")),
);
const packageSections = computed(() => {
  const list = searching.value
    ? packages.value.filter((item) => packageMatches(item, needle.value))
    : activeTab.value === "packages"
      ? packages.value
      : [];
  return packageSectionsOf(list);
});

const sections = computed(() =>
  activeTab.value === "compute" ? computeSections.value : databaseSections.value,
);

const searchGroups = computed(() => {
  if (!searching.value) return [];
  return [
    { key: "database", label: t("portal.resource.tabDatabase"), kind: "resources" as const, sections: databaseSections.value },
    { key: "compute", label: t("portal.resource.tabCompute"), kind: "resources" as const, sections: computeSections.value },
    { key: "packages", label: t("portal.resource.tabPackages"), kind: "packages" as const, sections: packageSections.value },
  ].filter((group) => group.sections.length > 0);
});

const catalogCount = computed(() =>
  activeTab.value === "packages" ? packages.value.length : resources.value.length,
);

const categoryCount = computed(() => {
  if (activeTab.value === "packages") {
    return new Set(packages.value.map((item) => item.category || "other")).size;
  }
  return new Set(resources.value.map((res) => categoryOf(res))).size;
});

function setTab(tab: ResourceTab) {
  if (activeTab.value === tab) return;
  activeTab.value = tab;
  query.value = "";
}

async function loadPackages() {
  packageLoading.value = true;
  packageError.value = "";
  try {
    const res = await apiFetch("/api/resources/runtime-packages");
    if (!res.ok) {
      packageError.value = t("common.error.withStatus", {
        message: t("portal.resource.loadFailed"),
        status: res.status,
      });
      return;
    }
    const data = await res.json();
    packages.value = (data.items || []) as RuntimePackageCard[];
    packageCategories.value = data.categories || [];
  } catch (exc) {
    packageError.value = exc instanceof Error ? exc.message : t("portal.resource.loadFailed");
  } finally {
    packageLoading.value = false;
  }
}

function reload() {
  void databaseCatalog.fetchResources({ scope_type: "public", tag: "database" });
  void computeCatalog.fetchResources({ scope_type: "public", tag: "compute" });
  void loadPackages();
}

onMounted(reload);
</script>

<template>
  <main class="main">
    <div class="scroll">
      <div class="pagehead">
        <div class="pagehead-row">
          <h1>{{ t("portal.resource.title") }}</h1>
          <div class="minirow">
            <div class="m">
              <div class="v">{{ catalogCount }}</div>
              <div class="l">{{ t("portal.resource.configured") }}</div>
            </div>
            <div class="m">
              <div class="v">{{ categoryCount }}</div>
              <div class="l">{{ t("portal.resource.categories") }}</div>
            </div>
          </div>
        </div>
        <div class="catalog-toolbar">
          <AtlasSearch
            v-model="query"
            class="pagehead-search"
            :placeholder="t('portal.resource.search')"
          />
          <AtlasPillSwitch
            :count="3"
            :index="activeTab === 'compute' ? 1 : activeTab === 'packages' ? 2 : 0"
            :label="t('portal.resource.tabsAria')"
          >
            <button
              type="button"
              role="tab"
              :class="{ active: activeTab === 'database' }"
              :aria-selected="activeTab === 'database'"
              @click="setTab('database')"
            >
              {{ t("portal.resource.tabDatabase") }}
            </button>
            <button
              type="button"
              role="tab"
              :class="{ active: activeTab === 'compute' }"
              :aria-selected="activeTab === 'compute'"
              @click="setTab('compute')"
            >
              {{ t("portal.resource.tabCompute") }}
            </button>
            <button
              type="button"
              role="tab"
              :class="{ active: activeTab === 'packages' }"
              :aria-selected="activeTab === 'packages'"
              @click="setTab('packages')"
            >
              {{ t("portal.resource.tabPackages") }}
            </button>
          </AtlasPillSwitch>
        </div>
      </div>

      <div class="wrap">
        <p v-if="error" class="state err">{{ error }}</p>
        <div v-else-if="loading" class="state">{{ t("common.loading") }}</div>
        <div v-else-if="searching ? !searchGroups.length : activeTab === 'packages' ? !packageSections.length : !sections.length" class="state">
          <AtlasIcon :name="activeTab === 'packages' ? 'i-flask' : activeTab === 'compute' ? 'i-cpu' : 'i-db'" />
          <div>{{ t("portal.resource.empty") }}</div>
        </div>

        <template v-else-if="searching">
          <div v-for="group in searchGroups" :key="group.key" class="search-module">
            <h2 class="search-module-title">{{ group.label }}</h2>
            <template v-if="group.kind === 'packages'">
              <section v-for="section in group.sections" :key="section.key" class="db-section">
                <h2>
                  {{ tEnum("portal.resource.packageCategories", section.key, section.title) }}
                  <span class="tag">{{ section.items.length }}</span>
                </h2>
                <div class="cardgrid">
                  <ResourceCatalogCard
                    v-for="item in section.items"
                    :key="item.name"
                    :title="item.display_name"
                    :text="item.summary"
                    :href="item.doc_url"
                  />
                </div>
              </section>
            </template>
            <template v-else>
              <section v-for="section in group.sections" :key="section.key" class="db-section">
                <h2>
                  {{ tEnum("enums.category", section.key) }}
                  <span class="tag">{{ section.items.length }}</span>
                </h2>
                <div class="cardgrid">
                  <ResourceCatalogCard
                    v-for="res in section.items"
                    :key="res.id"
                    :title="res.name"
                    :text="res.description || t('resources.noDescription')"
                    :href="docUrlOf(res)"
                  />
                </div>
              </section>
            </template>
          </div>
        </template>

        <template v-else-if="activeTab === 'packages'">
          <section v-for="section in packageSections" :key="section.key" class="db-section">
            <h2>
              {{ tEnum("portal.resource.packageCategories", section.key, section.title) }}
              <span class="tag">{{ section.items.length }}</span>
            </h2>
            <div class="cardgrid">
              <ResourceCatalogCard
                v-for="item in section.items"
                :key="item.name"
                :title="item.display_name"
                :text="item.summary"
                :href="item.doc_url"
              />
            </div>
          </section>
        </template>

        <template v-else>
          <section v-for="section in sections" :key="section.key" class="db-section">
            <h2>
              {{ tEnum("enums.category", section.key) }}
              <span class="tag">{{ section.items.length }}</span>
            </h2>
            <div class="cardgrid">
              <ResourceCatalogCard
                v-for="res in section.items"
                :key="res.id"
                :title="res.name"
                :text="descriptionOf(res)"
                :href="docUrlOf(res)"
              />
            </div>
          </section>
        </template>
      </div>
    </div>
  </main>
</template>
