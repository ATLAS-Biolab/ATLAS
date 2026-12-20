<template>
  <div
    class="login-page"
    :class="[mode === 'register' ? 'is-register' : 'is-login', { 'is-dark': isDark }]"
  >
    <div class="login-stage" aria-hidden="true">
      <img class="login-mol mol-orbs" src="/login/mol-orbs.png" alt="" decoding="async" />
      <img class="login-mol mol-core" src="/login/mol-core.png" alt="" decoding="async" />
    </div>

    <header class="login-header">
      <router-link to="/" class="login-home" :aria-label="t('portal.home.backHome')">
        <AtlasLogo class="login-home-logo" size="md" />
      </router-link>
      <div class="login-header-spacer" />
      <div class="lang-wrap" ref="langWrapRef">
        <button
          type="button"
          class="lang-btn"
          :aria-label="t('common.language')"
          :aria-expanded="langOpen"
          @click="langOpen = !langOpen"
        >
          <AtlasIcon name="i-locale" size="sm" />
          {{ LOCALE_NAMES[locale] }}
        </button>
        <ul v-if="langOpen" class="lang-menu atlas-menu" role="menu">
          <li v-for="opt in localePreferenceOptions()" :key="opt.value">
            <button
              type="button"
              role="menuitem"
              :class="{ active: opt.value === preference }"
              @click="pickLocale(opt.value)"
            >
              {{ opt.label }}
            </button>
          </li>
        </ul>
      </div>
    </header>

    <main class="login-main">
      <div class="stage-card">
        <aside class="stage-brand">
          <img class="stage-brand-mol" src="/login/mol-complex.png" alt="" decoding="async" />
          <div class="stage-brand-bottom">
            <h2 class="stage-headline">{{ t("portal.login.panelHeadline") }}</h2>
            <p class="stage-lead">{{ t("portal.login.panelLead") }}</p>
          </div>
        </aside>

        <section class="stage-form">
          <h1 class="login-title">
            {{
              mode === "login"
                ? t("portal.login.titleLogin")
                : mode === "register"
                  ? t("portal.login.titleRegister")
                  : t("portal.login.titleForgot")
            }}
          </h1>
          <p class="login-subtitle">{{ t("portal.login.subtitle") }}</p>

          <p v-if="route.query.account_deleted === '1'" role="status" class="atlas-hint">{{ t('portal.accountData.deleted') }}</p>
          <AccountAccessForm v-model:mode="mode" :invite="inviteQuery" @authenticated="goAfterAuth" />
        </section>
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter, useRoute } from "vue-router";
import AtlasLogo from "@/components/AtlasLogo.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AccountAccessForm from "@/components/AccountAccessForm.vue";
import { safeNextPath } from "@/lib/sessionAuth";
import { resolvedTheme, useThemePreferences } from "@/composables/useThemePreferences";
import { LOCALE_NAMES, localePreferenceOptions, t, useLocalePreference, type LocalePreference } from "@/i18n";
const router = useRouter();
const route = useRoute();
const inviteQuery = computed(() => (typeof route.query.invite === "string" ? route.query.invite : ""));
const modeQuery = computed(() => (route.query.mode === "register" ? "register" : ""));
const mode = ref<"login" | "register" | "forgot">(
  inviteQuery.value || modeQuery.value ? "register" : "login",
);
watch([inviteQuery, modeQuery], ([invite, requested]) => {
  if (invite || requested) mode.value = "register";
});
const { locale, preference, setPreference } = useLocalePreference();
useThemePreferences();
const isDark = computed(() => resolvedTheme.value === "dark");
const langOpen = ref(false);
const langWrapRef = ref<HTMLElement | null>(null);
function pickLocale(next: LocalePreference) { setPreference(next); langOpen.value = false; }
function onDocPointer(event: Event) {
  if (langOpen.value && event.target && !langWrapRef.value?.contains(event.target as Node)) langOpen.value = false;
}
function onDocKey(event: KeyboardEvent) { if (event.key === "Escape") langOpen.value = false; }
onMounted(() => {
  window.addEventListener("pointerdown", onDocPointer, true);
  window.addEventListener("keydown", onDocKey);
});
onUnmounted(() => {
  window.removeEventListener("pointerdown", onDocPointer, true);
  window.removeEventListener("keydown", onDocKey);
});
async function goAfterAuth(data: { user?: { role?: string } }) {
  const next = safeNextPath(route.query.next);
  await router.replace(next || (data.user?.role === "admin" ? "/admin" : "/projects"));
}
</script>

<style scoped>
.login-page {
  --login-bg: #ffffff;
  --login-card: #ffffff;
  --login-form: #ffffff;
  --login-input: #f4f4f5;
  --login-ink: #111318;
  --login-label: #000000;
  --login-muted: rgb(17 19 24 / 0.52);
  --login-line: rgb(17 19 24 / 0.08);
  --login-lang-bg: rgb(255 255 255 / 0.88);
  --login-lang-hover: rgb(17 19 24 / 0.05);
  --login-menu-bg: #ffffff;
  --login-shadow: 0 24px 64px rgb(0 0 0 / 0.1), 0 0 0 1px rgb(0 0 0 / 0.06);
  --login-brand-overlay: linear-gradient(
    180deg,
    rgb(255 255 255 / 0.08) 0%,
    transparent 36%,
    rgb(255 255 255 / 0.62) 100%
  );
  --login-headline: #111318;
  --login-lead: rgb(17 19 24 / 0.68);
  --login-headline-shadow: none;
  --login-lead-shadow: none;
  --login-icon: rgb(17 19 24 / 0.32);
  --login-placeholder: rgb(17 19 24 / 0.35);
  --login-focus-border: rgb(17 19 24 / 0.18);
  --login-focus-bg: #ececee;
  --login-autofill: #f4f4f5;
  --login-toggle: rgb(17 19 24 / 0.4);
  --login-forgot: rgb(17 19 24 / 0.45);
  --login-cta-bg: #111318;
  --login-cta-fg: #ffffff;
  --login-cta-hover: #2a2d33;
  --login-cta-disabled-bg: #d8dbe0;
  --login-cta-disabled-fg: rgb(17 19 24 / 0.38);
  --login-link: #111318;
  --login-mol-shadow: drop-shadow(0 12px 22px rgb(0 0 0 / 0.16));
  position: relative;
  isolation: isolate;
  overflow: hidden;
  min-height: 100%;
  min-height: 100dvh;
  display: flex;
  flex-direction: column;
  background: var(--login-bg);
  color: var(--login-ink);
  color-scheme: light;
  overscroll-behavior: none;
}

.login-page.is-dark {
  --login-bg: #000000;
  --login-card: #262626;
  --login-form: #262626;
  --login-input: rgb(255 255 255 / 0.07);
  --login-ink: #f4f6f9;
  --login-label: #ffffff;
  --login-muted: rgb(255 255 255 / 0.5);
  --login-line: rgb(255 255 255 / 0.08);
  --login-lang-bg: rgb(38 38 38 / 0.92);
  --login-lang-hover: rgb(255 255 255 / 0.08);
  --login-menu-bg: #262626;
  --login-shadow: 0 32px 90px rgb(0 0 0 / 0.55), 0 0 0 1px rgb(255 255 255 / 0.08);
  --login-brand-overlay: linear-gradient(
    180deg,
    rgb(38 38 38 / 0.18) 0%,
    transparent 34%,
    rgb(38 38 38 / 0.72) 100%
  );
  --login-headline: #f6f7fb;
  --login-lead: rgb(255 255 255 / 0.82);
  --login-headline-shadow: 0 10px 28px rgb(0 0 0 / 0.45);
  --login-lead-shadow: 0 2px 14px rgb(0 0 0 / 0.7);
  --login-icon: rgb(255 255 255 / 0.32);
  --login-placeholder: rgb(255 255 255 / 0.28);
  --login-focus-border: rgb(255 255 255 / 0.22);
  --login-focus-bg: rgb(255 255 255 / 0.1);
  --login-autofill: #2e2e2e;
  --login-toggle: rgb(255 255 255 / 0.38);
  --login-forgot: rgb(255 255 255 / 0.45);
  --login-cta-bg: #ffffff;
  --login-cta-fg: #111318;
  --login-cta-hover: #f3f5f8;
  --login-cta-disabled-bg: #3a404c;
  --login-cta-disabled-fg: rgb(255 255 255 / 0.4);
  --login-link: #ffffff;
  --login-mol-shadow: drop-shadow(0 16px 28px rgb(0 0 0 / 0.4));
  color-scheme: dark;
}

/* 登录卡片和胶囊轨道都是 surface-2，暗色下轨道会消失。只把组件已有的两层色阶抬高。 */
.login-page.is-dark :deep(.account-access) {
  --pill-track: var(--surface-3);
  --pill-thumb: var(--overlay-hover);
}

.login-page.is-dark :deep(.access-methods) {
  --surface-2: var(--pill-track);
  --surface-3: var(--pill-thumb);
}

:global(html:has(.login-page)),
:global(body:has(.login-page)),
:global(#app:has(.login-page)) {
  background: #ffffff;
}

:global(html:has(.login-page.is-dark)),
:global(body:has(.login-page.is-dark)),
:global(#app:has(.login-page.is-dark)) {
  background: #000000;
}

.login-stage {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  overflow: hidden;
}

.login-mol {
  position: absolute;
  display: block;
  max-width: none;
  user-select: none;
  will-change: transform;
  filter: var(--login-mol-shadow);
}

.mol-orbs {
  z-index: 3;
  right: 36px;
  top: 92px;
  width: min(22vw, 240px);
  animation: mol-float 22s ease-in-out -6s infinite;
}

.mol-core {
  z-index: 3;
  left: max(-6vw, -40px);
  bottom: -8%;
  width: min(24vw, 280px);
  animation: mol-float 24s ease-in-out -4s infinite;
}

@keyframes mol-float {
  0%,
  100% {
    transform: translate3d(0, 0, 0) rotate(-1.5deg);
  }
  50% {
    transform: translate3d(14px, -18px, 0) rotate(3deg);
  }
}

.login-header {
  position: relative;
  z-index: 4;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 20px 28px 0;
}

.login-home {
  display: flex;
  align-items: center;
  text-decoration: none;
}

.login-home-logo {
  height: 22px;
}

.login-header-spacer {
  flex: 1;
}

.lang-wrap {
  position: relative;
}

.lang-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  padding: 6px 14px;
  border: 1px solid var(--login-line);
  border-radius: 999px;
  background: var(--login-lang-bg);
  color: var(--login-muted);
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
  backdrop-filter: blur(12px);
}

.lang-btn:hover {
  color: var(--login-ink);
  background: var(--login-lang-hover);
}

.lang-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 20;
  margin: 0;
  list-style: none;
  min-width: 180px;
}

.lang-menu button:hover {
  background: var(--login-lang-hover);
}

.lang-menu button.active {
  color: var(--login-ink);
  font-weight: 600;
}

.login-main {
  position: relative;
  z-index: 2;
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px 20px 36px;
}

.stage-card {
  display: grid;
  grid-template-columns: 1.05fr 1fr;
  width: min(100%, 920px);
  min-height: 560px;
  overflow: hidden;
  border-radius: 24px;
  background: var(--login-card);
  box-shadow: var(--login-shadow);
  animation: stage-in 0.55s ease both;
}

@keyframes stage-in {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.985);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.stage-brand {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  overflow: hidden;
  padding: 36px 32px 32px;
  background: var(--login-card);
}

.stage-brand::after {
  content: "";
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background: var(--login-brand-overlay);
}

.stage-brand-mol {
  position: absolute;
  left: -10%;
  top: 10%;
  width: 128%;
  max-width: none;
  pointer-events: none;
  opacity: 1;
  filter: saturate(1.12) brightness(1.06);
  animation: mol-float 16s ease-in-out infinite;
}

.stage-brand-bottom {
  position: relative;
  z-index: 1;
}

.stage-headline {
  margin: 0;
  font-size: clamp(26px, 2.6vw, 34px);
  font-weight: 600;
  letter-spacing: -0.04em;
  line-height: 1.22;
  color: var(--login-headline);
  white-space: pre-line;
  text-shadow: var(--login-headline-shadow);
}

.stage-lead {
  margin: 12px 0 0;
  max-width: 34em;
  font-size: 13px;
  line-height: 1.7;
  color: var(--login-lead);
  text-shadow: var(--login-lead-shadow);
}

.stage-form {
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 40px 42px 36px;
  background: var(--login-form);
}

.login-title {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.03em;
  color: var(--login-ink);
}

.login-subtitle {
  margin: 8px 0 28px;
  font-size: 13px;
  color: var(--login-muted);
}

.is-register .stage-card {
  min-height: 0;
}

.is-register .stage-form {
  padding: 28px 36px 28px;
}

.is-register .login-subtitle {
  margin-bottom: 18px;
}

@media (max-width: 860px) {
  .mol-orbs,
  .mol-core {
    display: none;
  }

  .login-header {
    padding: 12px 12px 0;
  }

  .login-main {
    padding: 12px 14px 24px;
    align-items: flex-start;
  }

  .stage-card {
    grid-template-columns: 1fr;
    min-height: 0;
    border-radius: 18px;
  }

  .stage-brand {
    min-height: 168px;
    padding: 22px 22px 18px;
  }

  .stage-brand-mol {
    width: 86%;
    right: -16%;
    bottom: -36%;
    opacity: 0.88;
  }

  .stage-headline {
    font-size: 24px;
  }

  .stage-lead {
    display: none;
  }

  .stage-form {
    padding: 24px 22px 22px;
  }
}

@media (max-height: 760px) {
  .is-register .login-main {
    align-items: flex-start;
  }

  .is-register .stage-brand {
    padding: 24px 28px 20px;
  }

  .is-register .stage-headline {
    font-size: 24px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .login-mol,
  .stage-brand-mol,
  .stage-card {
    animation: none;
  }
}
</style>
