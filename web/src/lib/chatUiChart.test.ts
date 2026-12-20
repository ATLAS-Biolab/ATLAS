import { describe, expect, it } from "vitest";
import { CHAT_UI_CHART_COLORS, toChartJsConfig } from "@/lib/chatUiChart";

describe("toChartJsConfig", () => {
  it("maps series to Chart.js labels and datasets", () => {
    const cfg = toChartJsConfig({
      type: "line",
      title: "R&D",
      series: [{ name: "Spend", data: [{ x: "2021", y: 12 }, { x: "2022", y: 19 }] }],
    });
    expect(cfg).not.toBeNull();
    expect(cfg?.type).toBe("line");
    expect(cfg?.data.labels).toEqual(["2021", "2022"]);
    expect(cfg?.data.datasets[0]).toMatchObject({
      label: "Spend",
      data: [12, 19],
      backgroundColor: CHAT_UI_CHART_COLORS[0],
    });
  });

  it("passes through Chart.js data for pie, doughnut, radar", () => {
    for (const type of ["pie", "doughnut", "radar"]) {
      const cfg = toChartJsConfig({
        type,
        data: { labels: ["A", "B"], datasets: [{ data: [3, 7] }] },
      });
      expect(cfg?.type).toBe(type);
      expect(cfg?.data.labels).toEqual(["A", "B"]);
      expect(cfg?.data.datasets[0].data).toEqual([3, 7]);
    }
  });

  it("keeps scatter points as {x,y}", () => {
    const cfg = toChartJsConfig({
      type: "scatter",
      series: [{ name: "pts", data: [{ x: 1, y: 2 }, { x: 3, y: 4 }] }],
    });
    expect(cfg?.data.datasets[0].data).toEqual([
      { x: 1, y: 2 },
      { x: 3, y: 4 },
    ]);
  });

  it("merges caller options on top of defaults", () => {
    const cfg = toChartJsConfig({
      type: "bar",
      data: { labels: ["A"], datasets: [{ data: [1] }] },
      options: { indexAxis: "y" },
    });
    expect(cfg?.options.indexAxis).toBe("y");
    expect(cfg?.options.responsive).toBe(true);
  });

  it("returns null when there is no data", () => {
    expect(toChartJsConfig({ type: "bar" })).toBeNull();
    expect(toChartJsConfig({ type: "bar", series: [] })).toBeNull();
  });
});
