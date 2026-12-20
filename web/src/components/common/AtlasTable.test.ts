import { createApp, h, nextTick, reactive } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import AtlasTable from "./AtlasTable.vue";

let app: ReturnType<typeof createApp> | null = null;
let host: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  host?.remove();
  app = null;
  host = null;
});

function mountTable(
  initialProps: Record<string, unknown> = {},
  slots: Record<string, () => unknown> = {},
) {
  host = document.createElement("div");
  document.body.appendChild(host);
  const props = reactive({ ...initialProps });
  app = createApp({
    render: () => h(AtlasTable, props, slots),
  });
  app.mount(host);
  const root = host.querySelector<HTMLElement>(".atlas-table-root");
  if (!root) throw new Error("missing .atlas-table-root");
  return { props, root };
}

describe("AtlasTable", () => {
  it("renders table structure with head, body, top, footer, and custom tableClass", () => {
    const { root } = mountTable(
      { fill: true, tableClass: "users-grid" },
      {
        top: () => h("div", { class: "batch-bar" }, "Top bar"),
        head: () => h("tr", [h("th", "Name"), h("th", { class: "num" }, "Count")]),
        default: () => h("tr", [h("td", "Alice"), h("td", { class: "num" }, "42")]),
        footer: () => h("span", "Total 1"),
      },
    );

    expect(root.classList.contains("atlas-table-root--fill")).toBe(true);
    expect(root.querySelector(".batch-bar")?.textContent).toBe("Top bar");
    const table = root.querySelector("table.atlas-table.data-table.users-grid");
    expect(table).not.toBeNull();
    expect(table?.querySelectorAll("thead th").length).toBe(2);
    expect(table?.querySelectorAll("tbody tr").length).toBe(1);
    expect(table?.querySelector("tbody td")?.textContent).toBe("Alice");
    expect(root.querySelector(".atlas-table-footer")?.textContent).toContain("Total 1");
  });

  it("toggles between loading, empty, and table content", async () => {
    const { props, root } = mountTable(
      { loading: true, empty: false, loadingText: "Loading rows…", emptyText: "Nothing here" },
      {
        head: () => h("tr", [h("th", "Col")]),
        default: () => h("tr", [h("td", "Row 1")]),
      },
    );

    expect(root.querySelector("table")).toBeNull();
    expect(root.querySelector(".atlas-table-msg")?.textContent).toBe("Loading rows…");

    props.loading = false;
    props.empty = true;
    await nextTick();
    expect(root.querySelector("table")).toBeNull();
    expect(root.querySelector(".atlas-table-msg")?.textContent).toBe("Nothing here");

    props.empty = false;
    await nextTick();
    expect(root.querySelector(".atlas-table-state")).toBeNull();
    expect(root.querySelector("table tbody td")?.textContent).toBe("Row 1");
  });

  it("supports custom loading and empty slots", async () => {
    const { props, root } = mountTable(
      { loading: true, empty: true },
      {
        loading: () => h("div", { class: "custom-loading" }, "Spinner"),
        empty: () => h("div", { class: "custom-empty" }, "Custom Empty"),
      },
    );

    expect(root.querySelector(".custom-loading")?.textContent).toBe("Spinner");

    props.loading = false;
    await nextTick();
    expect(root.querySelector(".custom-empty")?.textContent).toBe("Custom Empty");
  });
});
