import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it, vi } from "vitest";
import { __resetLocaleForTests, setLocalePreference } from "@/i18n";
import ResourcesView from "./ResourcesView.vue";

vi.mock("@/composables/useAuth", () => ({ authHeaders: () => ({}) }));

let app: ReturnType<typeof createApp> | undefined;
let root: HTMLDivElement;

afterEach(() => {
  app?.unmount();
  root?.remove();
  vi.unstubAllGlobals();
  localStorage.clear();
  __resetLocaleForTests();
});

async function mountResources() {
  setLocalePreference("zh-CN");
  const compute = [
    ["RNAfold", "rna_structure"],
    ["LinearDesign", "nucleic_design"],
    ["ADMET-AI", "admet"],
    ["AiZynthFinder", "retrosynthesis"],
    ["PocketXMol", "molecule_generation"],
    ["RFD4-Proteina", "design"],
  ].map(([name, category]) => ({ id: name, name, slug: name, category }));
  const items = [
    { name: "selfies", display_name: "SELFIES", group: "B", category: "cheminformatics" },
    { name: "matplotlib", display_name: "Matplotlib", group: "B", category: "visualization" },
    { name: "gseapy", display_name: "GSEApy", group: "C", category: "enrichment" },
  ];
  vi.stubGlobal("fetch", vi.fn(async (input: string) => ({
    ok: true,
    json: async () => input.includes("runtime-packages") ? {
      categories: [
        { id: "cheminformatics", title: "Chemistry" },
        { id: "visualization", title: "Plots" },
        { id: "enrichment", title: "Enrichment" },
      ],
      items,
    } : {
      items: input.includes("compute")
        ? compute
        : [{ id: "uniprot", name: "UniProt", slug: "uniprot", category: "protein", description: "蛋白序列与功能" }],
    },
  })));
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(ResourcesView) });
  app.mount(root);
  await vi.waitUntil(() => vi.mocked(fetch).mock.calls.length === 3);
  await nextTick();
}

describe("ResourcesView classification", () => {
  it("shows RNA analysis, sequence design and chemical tasks in specific sections", async () => {
    await mountResources();
    root.querySelectorAll<HTMLButtonElement>("[role=tab]")[1].click();
    await nextTick();
    const headings = [...root.querySelectorAll("h2")].map((item) => item.textContent);
    expect(headings.join(" ")).toContain("RNA 结构与热力学");
    expect(headings.join(" ")).toContain("核酸序列设计");
    expect(headings.join(" ")).toContain("逆合成规划");
    expect(headings.join(" ")).not.toContain("未分类");
    expect(root.querySelectorAll("h3")).toHaveLength(6);
  });

  it("groups software by purpose even when installation groups match", async () => {
    await mountResources();
    root.querySelectorAll<HTMLButtonElement>("[role=tab]")[2].click();
    await nextTick();
    const sections = [...root.querySelectorAll("section")];
    expect(sections).toHaveLength(3);
    expect(sections[0].textContent).toContain("SELFIES");
    expect(sections[0].textContent).not.toContain("Matplotlib");
    expect(sections[1].querySelector("h2")?.textContent).toContain("绘图与可视化");
    expect(sections[1].textContent).toContain("Matplotlib");
    expect(sections[2].textContent).toContain("基因集富集");
    const input = root.querySelector("input")!;
    input.value = "matplotlib";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(root.querySelectorAll("section")).toHaveLength(1);
    expect(root.querySelector("h3")?.textContent).toBe("Matplotlib");
  });

  it("searches data, compute and software from the current tab", async () => {
    await mountResources();
    const input = root.querySelector("input")!;
    input.value = "RNAfold";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(root.textContent).toContain("计算工具");
    expect(root.textContent).toContain("RNAfold");
    expect(root.textContent).not.toContain("UniProt");

    input.value = "UniProt";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    root.querySelectorAll<HTMLButtonElement>("[role=tab]")[1].click();
    await nextTick();
    input.value = "UniProt";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(root.textContent).toContain("数据资源");
    expect(root.textContent).toContain("UniProt");
    expect(root.textContent).not.toContain("RNAfold");

    input.value = "Matplotlib";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await nextTick();
    expect(root.textContent).toContain("软件工具");
    expect(root.textContent).toContain("Matplotlib");
  });

  it("shows the popover only when the card text is truncated", async () => {
    await mountResources();
    vi.useFakeTimers();
    const cards = [...root.querySelectorAll<HTMLElement>(".atlas-popover")];
    const plain = cards.find((card) => card.textContent?.includes("Matplotlib"));
    plain?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await vi.advanceTimersByTimeAsync(80);
    await nextTick();
    expect(document.body.querySelector("[role=tooltip]")).toBeNull();

    const uniprot = cards.find((card) => card.textContent?.includes("UniProt"));
    const desc = uniprot?.querySelector(".db-desc") as HTMLElement;
    Object.defineProperty(desc, "clientHeight", { configurable: true, value: 36 });
    Object.defineProperty(desc, "scrollHeight", { configurable: true, value: 96 });
    uniprot?.dispatchEvent(new PointerEvent("pointerenter", { bubbles: true, pointerType: "mouse" }));
    await vi.advanceTimersByTimeAsync(80);
    await nextTick();
    const tip = document.body.querySelector("[role=tooltip]");
    expect(tip?.textContent).toContain("UniProt");
    expect(tip?.textContent).toContain("蛋白序列与功能");
    vi.useRealTimers();
  });
});
