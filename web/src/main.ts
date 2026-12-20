import { createApp, watch } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import { initThemePreferences } from "./composables/useThemePreferences";
import { registerCoreExtensions } from "./extensions/core";
import { registerPharmaExtension } from "./extensions/pharma";
import i18n, { initLocalePreferences, locale, t } from "./i18n";
import { applyDocumentMeta } from "./lib/documentMeta";
import { installFrontendFreshness } from "./lib/frontendFreshness";
import { installAuthFetchInterceptor } from "./lib/sessionAuth";
import { router } from "./router";
import "./styles/theme.css";
import "./styles/design/tokens.css";
import "./styles/design/utilities.css";
import "./styles/design/home-layout.css";
import "./styles/global.css";
import "./styles/feedback.css";
import "./styles/markdown.css";

function syncDocumentMeta(path: string, titleKey?: string) {
  applyDocumentMeta({
    path,
    titleKey,
    t,
    locale: locale.value,
    origin: window.location.origin,
  });
}

router.afterEach((to) => {
  syncDocumentMeta(to.path, to.meta.title as string | undefined);
});

watch(locale, () => {
  const current = router.currentRoute.value;
  syncDocumentMeta(current.path, current.meta.title as string | undefined);
});

initThemePreferences();
initLocalePreferences();
registerCoreExtensions();
registerPharmaExtension();
const app = createApp(App);
app.use(createPinia());
installFrontendFreshness();
installAuthFetchInterceptor();
app.use(router);
app.use(i18n);
app.mount("#app");
