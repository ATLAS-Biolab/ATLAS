import { describe, expect, it } from "vitest";
import { decideAgentPreviewOpen } from "@/composables/previewOpenPolicy";

describe("decideAgentPreviewOpen", () => {
  it("opens when the preview pane is empty", () => {
    expect(
      decideAgentPreviewOpen({ incomingPath: "/workspace/report.md" }),
    ).toBe("open");
  });

  it("refreshes when the user is already looking at the same file", () => {
    expect(
      decideAgentPreviewOpen({
        incomingPath: "report.md",
        currentPreviewPath: "/workspace/report.md",
      }),
    ).toBe("refresh");
  });

  it("reveals only when another file is already open", () => {
    expect(
      decideAgentPreviewOpen({
        incomingPath: "/workspace/chart.png",
        currentPreviewPath: "/workspace/report.md",
      }),
    ).toBe("reveal");
  });
});
