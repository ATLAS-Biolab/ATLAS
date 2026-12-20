import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import CsvPreview from "./CsvPreview.vue";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

function mount(path: string, content: string): HTMLElement {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () => h(CsvPreview, { path, content }),
  });
  app.mount(root);
  return root;
}

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

describe("CsvPreview", () => {
  it("renders csv as a spreadsheet grid instead of a raw blob", async () => {
    mount(
      "assets/chembl_approved_reference.csv",
      "smiles,name,id\nCCO,ETHANOL,CHEMBL1\nCCN,ETHYLAMINE,CHEMBL2\n",
    );
    await nextTick();
    const headers = [...(root?.querySelectorAll(".header-row .head") ?? [])].map(
      (el) => (el.textContent || "").trim(),
    );
    const cells = [...(root?.querySelectorAll("tbody .cell") ?? [])].map((el) =>
      (el.textContent || "").trim(),
    );
    expect(root?.querySelector("pre")).toBeNull();
    expect(headers).toEqual(["smiles", "name", "id"]);
    expect(cells).toContain("CCO");
    expect(cells).toContain("ETHANOL");
    expect(root?.textContent).toContain("2 行");
  });

  it("renders only a window of rows and pads the rest", async () => {
    const lines = ["id,name", ...Array.from({ length: 5000 }, (_, i) => `${i},row-${i}`)];
    const host = mount("/workspace/big.csv", lines.join("\n"));
    await nextTick();

    const bodyRows = host.querySelectorAll("tbody tr:not(.spacer)");
    expect(bodyRows.length).toBeGreaterThan(0);
    expect(bodyRows.length).toBeLessThan(100);
    expect(bodyRows[0]!.querySelector(".row-num")!.textContent).toBe("2");
    const bottom = host.querySelector<HTMLElement>("tbody tr.spacer td")!;
    expect(parseInt(bottom.style.height, 10)).toBe((5000 - bodyRows.length) * 28);
    expect(host.querySelectorAll("colgroup col")).toHaveLength(3);
  });
});
