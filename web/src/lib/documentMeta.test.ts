import { describe, expect, it } from "vitest";
import en from "@/locales/en-US.json";
import zh from "@/locales/zh-CN.json";
import indexHtml from "../../index.html?raw";
import { applyDocumentMeta } from "./documentMeta";

function translate(home: { seoTitle: string; seoDescription: string }) {
  return (key: string) => {
    if (key === "portal.home.seoTitle") return home.seoTitle;
    if (key === "portal.home.seoDescription") return home.seoDescription;
    if (key === "portal.routes.login") return "登录";
    throw new Error(key);
  };
}

describe("documentMeta", () => {
  it("describes the home page as a research agent platform", () => {
    applyDocumentMeta({
      path: "/",
      t: translate(zh.portal.home),
      locale: "zh-CN",
      origin: "https://atlas.example.org",
    });

    expect(document.title).toBe("ATLAS · 开源科研智能体平台");
    expect(document.querySelector('meta[name="description"]')?.getAttribute("content")).toBe(
      zh.portal.home.seoDescription,
    );
    expect(zh.portal.home.seoDescription).toContain("开源科研智能体平台");
    expect(zh.portal.home.seoDescription).not.toContain("ClinicalTrials");
    expect(en.portal.home.seoTitle).toContain("Research");
    expect(en.portal.home.seoDescription.toLowerCase()).toContain("agent platform");
    expect(document.querySelector('meta[property="og:url"]')?.getAttribute("content")).toBe(
      "https://atlas.example.org/",
    );

    expect(indexHtml).toContain(zh.portal.home.seoTitle);
    expect(indexHtml).toContain(zh.portal.home.seoDescription);
  });

  it("keeps an inner page title without replacing the product description", () => {
    applyDocumentMeta({
      path: "/login/",
      titleKey: "portal.routes.login",
      t: translate(en.portal.home),
      locale: "en-US",
    });

    expect(document.title).toBe("ATLAS · 登录");
    expect(document.querySelector('meta[property="og:title"]')?.getAttribute("content")).toBe(
      en.portal.home.seoTitle,
    );
    expect(document.querySelector('meta[property="og:locale"]')?.getAttribute("content")).toBe("en_US");
  });
});
