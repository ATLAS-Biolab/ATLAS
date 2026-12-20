<template>
  <img
    class="atlas-logo"
    :class="[`atlas-logo--${size}`, { 'atlas-logo--mark': mark }]"
    :src="logoSrc"
    alt="ATLAS"
    decoding="async"
  />
</template>

<script setup lang="ts">
import { computed } from "vue";
import { useThemePreferences } from "@/composables/useThemePreferences";

const props = withDefaults(
  defineProps<{
    /** sm: compact · md: default · lg: header / sidebar */
    size?: "sm" | "md" | "lg";
    /** 侧栏折叠等场景：使用浏览器 favicon 作为 mark */
    mark?: boolean;
  }>(),
  { size: "md", mark: false },
);

const { mode } = useThemePreferences();

const isDark = computed(() => {
  if (mode.value === "dark") return true;
  if (mode.value === "light") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
});

const logoSrc = computed(() => {
  if (props.mark) return "/favicon.png";
  return isDark.value ? "/logo-dark.png" : "/logo.png";
});
</script>

<style scoped>
.atlas-logo {
  display: block;
  width: auto;
  object-fit: contain;
  flex: none;
}

.atlas-logo--sm {
  height: 20px;
}

.atlas-logo--md {
  height: 26px;
}

.atlas-logo--lg {
  height: 70px;
}

.atlas-logo--mark {
  width: 28px;
  height: 28px;
}
</style>
