import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import MoleculeUiBlock from "./MoleculeUiBlock.vue";
import type { UiBlock } from "@/types/message";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mountMolecule(block: UiBlock, extra: Record<string, unknown> = {}): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({ render: () => h(MoleculeUiBlock, { block, ...extra }) });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("MoleculeUiBlock (standalone smiles_draw surface)", () => {
  it("renders molecule SVG with zoom, edit, and download actions", async () => {
    const el = mountMolecule({
      kind: "molecule",
      title: "2D structure",
      payload: {
        smiles: "CCO",
        svg: "<svg xmlns='http://www.w3.org/2000/svg'><circle r='2'/></svg>",
        artifact_path: "/workspace/compounds/ethanol.svg",
      },
    });
    await nextTick();
    expect(el.querySelector(".molecule .svg svg")).not.toBeNull();
    expect(el.querySelector(".smiles")?.textContent).toBe("CCO");
    const labels = [...el.querySelectorAll(".mol-btn")].map((b) => b.getAttribute("aria-label"));
    expect(labels).toContain("放大");
    expect(labels).toContain("下载");
    expect(el.querySelector('.mol-btn use[href="#i-expand"]')).not.toBeNull();
    expect(el.querySelector('.mol-btn use[href="#i-download"]')).not.toBeNull();
    (el.querySelector(".molecule-preview") as HTMLElement).click();
    await nextTick();
    expect(document.querySelector(".svg-lightbox")).not.toBeNull();
    expect(document.querySelector(".svg-lightbox-title")?.textContent).toBe("CCO");
  });

  it("sanitizes malicious SVG markup and CSS/XLink bypass vectors before rendering", async () => {
    const el = mountMolecule({
      kind: "molecule",
      payload: {
        smiles: "CCO",
        svg: `<!-- leading comment --><svg xmlns="http://www.w3.org/2000/svg" xmlns:x="http://www.w3.org/1999/xlink" onload="alert(1)">
          <script>alert(1)</script>
          <foreignObject width="10" height="10"><img src="x" onerror="alert(2)"/></foreignObject>
          <a x:href="java&#x09;script:alert(3)"><rect width="10" height="10"/></a>
          <use x:href="https://evil.example/payload.svg#p"/>
          <desc><title/></desc>
          <rect width="10" height="10" fill="url(https://evil.example/leak.svg#p)" style="opacity:1;fill:#FFFFFF;position:fixed;z-index:999999"/>
          <circle r="4" onclick="alert(4)" style="background:u\\72 l(https://evil.example/css)"/>
        </svg>`,
      },
    });
    await nextTick();
    const html = el.querySelector(".molecule .svg")?.innerHTML ?? "";
    expect(el.querySelector(".molecule .svg svg")).not.toBeNull();
    expect(el.querySelector(".molecule .svg circle")).not.toBeNull();
    expect(el.querySelector(".molecule .svg script")).toBeNull();
    expect(el.querySelector(".molecule .svg foreignObject")).toBeNull();
    expect(el.querySelector(".molecule .svg a")).toBeNull();
    expect(el.querySelector(".molecule .svg use")).toBeNull();
    expect(el.querySelector(".molecule .svg desc title")).toBeNull();
    expect(el.querySelector(".molecule .svg [onload]")).toBeNull();
    expect(el.querySelector(".molecule .svg [onclick]")).toBeNull();
    expect(html).not.toContain("evil.example");
    expect(html).not.toContain("position:fixed");
    expect(html).not.toContain("z-index");
    expect(html).not.toContain("javascript");
    // Legitimate RDKit presentation properties survive intact.
    expect(html).toContain("fill:#FFFFFF");
  });

  it("does not render an empty white frame when svg markup is absent", async () => {
    const el = mountMolecule({
      kind: "molecule",
      payload: { smiles: "CCO", svg: "" },
    });
    await nextTick();
    expect(el.querySelector(".molecule-frame")).toBeNull();
    expect(el.querySelector(".smiles")?.textContent).toBe("CCO");
  });
});
