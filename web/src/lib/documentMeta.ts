function setMeta(attr: "name" | "property", key: string, content: string) {
  let el = document.head.querySelector(`meta[${attr}="${key}"]`);
  if (!el) {
    el = document.createElement("meta");
    el.setAttribute(attr, key);
    document.head.appendChild(el);
  }
  el.setAttribute("content", content);
}

/** 首页标题和描述走产品定位；站内页只改标签标题，分享卡片仍用同一句定位。 */
export function applyDocumentMeta(input: {
  path: string;
  titleKey?: string;
  t: (key: string) => string;
  locale: string;
  origin?: string;
}): void {
  const path = input.path.length > 1 && input.path.endsWith("/") ? input.path.slice(0, -1) : input.path;
  const seoTitle = input.t("portal.home.seoTitle");
  const description = input.t("portal.home.seoDescription");
  document.title = path === "/" ? seoTitle : input.titleKey ? `ATLAS · ${input.t(input.titleKey)}` : "ATLAS";
  setMeta("name", "description", description);
  setMeta("property", "og:title", seoTitle);
  setMeta("property", "og:description", description);
  setMeta("property", "og:type", "website");
  setMeta("property", "og:locale", input.locale === "en-US" ? "en_US" : "zh_CN");
  setMeta("name", "twitter:card", "summary");
  setMeta("name", "twitter:title", seoTitle);
  setMeta("name", "twitter:description", description);
  if (input.origin) setMeta("property", "og:url", `${input.origin}/`);
}
