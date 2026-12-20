/** Atlas series colors for chat_ui Chart.js blocks. */
export const CHAT_UI_CHART_COLORS = ["#2F5BEA", "#6366F1", "#15915F", "#B07908", "#CF4034"];

export type ChatUiChartPayload = {
  title?: unknown;
  type?: unknown;
  data?: unknown;
  options?: unknown;
  series?: unknown;
};

export type ChartJsConfig = {
  type: string;
  data: { labels?: unknown[]; datasets: Record<string, unknown>[] };
  options: Record<string, unknown>;
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function paintDataset(dataset: Record<string, unknown>, index: number): Record<string, unknown> {
  const color = CHAT_UI_CHART_COLORS[index % CHAT_UI_CHART_COLORS.length];
  const next = { ...dataset };
  if (next.backgroundColor == null) next.backgroundColor = color;
  if (next.borderColor == null) next.borderColor = color;
  if (next.borderWidth == null) next.borderWidth = 0;
  return next;
}

function seriesToData(series: unknown[], type: string): ChartJsConfig["data"] | null {
  const first = asRecord(series[0]);
  const firstPoints = Array.isArray(first?.data) ? first.data : [];
  if (!firstPoints.length) return null;

  const pointish = type === "scatter" || type === "bubble";
  if (pointish) {
    return {
      datasets: series.map((raw, index) => {
        const item = asRecord(raw) || {};
        const points = Array.isArray(item.data) ? item.data : [];
        return paintDataset(
          {
            label: typeof item.name === "string" ? item.name : `Series ${index + 1}`,
            data: points,
          },
          index,
        );
      }),
    };
  }

  const labels = firstPoints.map((point) => {
    const rec = asRecord(point);
    return rec?.x ?? "";
  });
  return {
    labels,
    datasets: series.map((raw, index) => {
      const item = asRecord(raw) || {};
      const points = Array.isArray(item.data) ? item.data : [];
      return paintDataset(
        {
          label: typeof item.name === "string" ? item.name : `Series ${index + 1}`,
          data: points.map((point) => {
            const rec = asRecord(point);
            return Number(rec?.y ?? 0);
          }),
        },
        index,
      );
    }),
  };
}

function defaultOptions(
  type: string,
  title: string,
  datasetCount: number,
  extra: Record<string, unknown> | null,
): Record<string, unknown> {
  const cartesian = type !== "pie" && type !== "doughnut" && type !== "polarArea";
  const base: Record<string, unknown> = {
    responsive: true,
    maintainAspectRatio: false,
    plugins: {
      legend: { display: datasetCount > 1 || !cartesian },
      title: title ? { display: true, text: title, color: "#0B0C0E" } : { display: false },
    },
  };
  if (cartesian) {
    base.scales = {
      x: {
        grid: { display: false },
        ticks: { color: "#6B7079" },
        border: { color: "#C9CCD3" },
      },
      y: {
        grid: { color: "#EBECF0" },
        ticks: { color: "#6B7079" },
        border: { display: false },
      },
    };
  }
  return extra ? { ...base, ...extra } : base;
}

/** Turn a chat_ui chart payload into a Chart.js config. */
export function toChartJsConfig(payload: ChatUiChartPayload): ChartJsConfig | null {
  const type = typeof payload.type === "string" && payload.type.trim() ? payload.type.trim() : "bar";
  const title = typeof payload.title === "string" ? payload.title : "";
  const extra = asRecord(payload.options);
  const native = asRecord(payload.data);
  const nativeSets = Array.isArray(native?.datasets) ? native.datasets : [];

  if (nativeSets.length) {
    const datasets = nativeSets.map((raw, index) => paintDataset(asRecord(raw) || {}, index));
    return {
      type,
      data: {
        ...(Array.isArray(native?.labels) ? { labels: native.labels } : {}),
        datasets,
      },
      options: defaultOptions(type, title, datasets.length, extra),
    };
  }

  const series = Array.isArray(payload.series) ? payload.series : [];
  if (!series.length) return null;
  const data = seriesToData(series, type);
  if (!data) return null;
  return {
    type,
    data,
    options: defaultOptions(type, title, data.datasets.length, extra),
  };
}
