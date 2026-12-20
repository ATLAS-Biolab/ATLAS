import { describe, expect, it } from "vitest";
import {
  INVOKED_SKILLS_HEADING,
  isSkillRestoreMessage,
  mentionIconUrl,
  openableMentionPath,
  projectUserMessage,
  userMessageCopyText,
  userMessageNavText,
} from "@/lib/userMessageDisplay";

describe("isSkillRestoreMessage", () => {
  it("recognizes the skill_restore flag", () => {
    expect(isSkillRestoreMessage({ display_content: "", data: { skill_restore: true } })).toBe(
      true,
    );
  });

  it("recognizes already-projected restore text", () => {
    expect(
      isSkillRestoreMessage({
        display_content: `${INVOKED_SKILLS_HEADING}\nThese skills were loaded earlier`,
      }),
    ).toBe(true);
  });

  it("leaves ordinary user text alone", () => {
    expect(isSkillRestoreMessage({ display_content: "不用，还有什么值得研究的吗" })).toBe(false);
  });
});

describe("projectUserMessage", () => {
  it("uses structured composer_mentions for chips", () => {
    const projected = projectUserMessage({
      display_content: "这个文件说明了什么",
      data: {
        composer_mentions: [
          {
            kind: "workspace_path",
            id: "/workspace/liver_fibrosis_targets_overview.md",
            label: "liver_fibrosis_targets_overview.md",
          },
        ],
      },
    });
    expect(projected.text).toBe("这个文件说明了什么");
    expect(projected.mentions).toHaveLength(1);
    expect(projected.mentions[0].label).toBe("liver_fibrosis_targets_overview.md");
    expect(projected.quotes).toEqual([]);
    expect(projected.parts?.[0]?.type).toBe("mention");
  });

  it("keeps an @ mention where the sent text placed it", () => {
    const mention = {
      kind: "resource",
      id: "skill_visualizer",
      label: "visualizer-design-guide",
    };
    const projected = projectUserMessage({
      display_content:
        "搜索一下现在减肥药的市场情况，只能用 @visualizer-design-guide 这个skills里面的指导来生成",
      data: { composer_mentions: [mention] },
    });
    expect(projected.parts).toEqual([
      { type: "text", text: "搜索一下现在减肥药的市场情况，只能用 " },
      { type: "mention", mention },
      { type: "text", text: " 这个skills里面的指导来生成" },
    ]);
  });

    it("dedupes the same resource when @ and a leftover slash mention collide", () => {
    const projected = projectUserMessage({
      display_content: "方法 A 和方法 B 的核心差异是什么？",
      data: {
        composer_mentions: [
          { kind: "resource", id: "res_examplehub", label: "ExampleHub Copilot" },
          { kind: "resource", id: "res_examplehub", label: "ExampleHub Copilot" },
        ],
      },
    });
    expect(projected.mentions).toHaveLength(1);
    expect(projected.mentions[0].label).toBe("ExampleHub Copilot");
  });

  it("recovers chips from legacy absolute-path injection text", () => {
    const projected = projectUserMessage({
      display_content:
        "Referenced path resolves to: /tmp/workspace/users/u1/sessions/web_abc/report.md\n\n这个文件说明了什么",
    });
    expect(projected.text).toBe("这个文件说明了什么");
    expect(projected.mentions[0]?.label).toBe("report.md");
    expect(projected.quotes).toEqual([]);
  });

  it("hides a reply quote fence and keeps a short chip payload", () => {
    const projected = projectUserMessage({
      display_content:
        "```quote:atlas-message\n结构与化学：2025 年 cryo-EM 结构\n```\n\n这段什么意思",
    });
    expect(projected.text).toBe("这段什么意思");
    expect(projected.quotes).toEqual([
      { path: "atlas-message", excerpt: "结构与化学：2025 年 cryo-EM 结构" },
    ]);
    expect(projected.parts?.[0]).toEqual({
      type: "quote",
      quote: { path: "atlas-message", excerpt: "结构与化学：2025 年 cryo-EM 结构" },
    });
  });

  it("hides file-quote fences and keeps the user question", () => {
    const projected = projectUserMessage({
      display_content:
        "```markdown:/workspace/timp1/TIMP1_target_report.md\n靶点：TIMP1\n```\n\n这段在说什么",
    });
    expect(projected.text).toBe("这段在说什么");
    expect(projected.quotes).toEqual([
      { path: "/workspace/timp1/TIMP1_target_report.md", excerpt: "靶点：TIMP1" },
    ]);
    expect(projected.mentions).toEqual([]);
  });

  it("keeps an inline quote between typed words", () => {
    const projected = projectUserMessage({
      display_content:
        "请看\n```markdown:/workspace/docs/note.md\n视角：平台\n```\n这段什么意思",
    });
    expect(projected.parts).toEqual([
      { type: "text", text: "请看" },
      { type: "quote", quote: { path: "/workspace/docs/note.md", excerpt: "视角：平台" } },
      { type: "text", text: "这段什么意思" },
    ]);
  });
});

describe("userMessageCopyText", () => {
  it("joins chips and text", () => {
    expect(
      userMessageCopyText({
        text: "hello",
        mentions: [{ kind: "workspace_path", id: "/workspace/a.md", label: "a.md" }],
        quotes: [],
      }),
    ).toBe("@a.md\nhello");
  });

  it("copies filename and excerpt instead of the wire fence", () => {
    expect(
      userMessageCopyText({
        text: "请总结",
        mentions: [],
        quotes: [{ path: "/workspace/docs/note.md", excerpt: "视角：平台" }],
        parts: [
          { type: "quote", quote: { path: "/workspace/docs/note.md", excerpt: "视角：平台" } },
          { type: "text", text: "请总结" },
        ],
      }),
    ).toBe("note.md\n视角：平台\n请总结");
  });

  it("copies an inline quote between typed words", () => {
    expect(
      userMessageCopyText({
        text: "请看这段",
        mentions: [],
        quotes: [{ path: "/workspace/docs/note.md", excerpt: "视角：平台" }],
        parts: [
          { type: "text", text: "请看" },
          { type: "quote", quote: { path: "/workspace/docs/note.md", excerpt: "视角：平台" } },
          { type: "text", text: "这段" },
        ],
      }),
    ).toBe("请看\nnote.md\n视角：平台\n这段");
  });
});

describe("userMessageNavText", () => {
  it("prefers the user question over the quoted excerpt", () => {
    expect(
      userMessageNavText({
        text: "这段什么意思",
        mentions: [],
        quotes: [{ path: "/workspace/docs/note.md", excerpt: "视角：平台通用能力建设" }],
      }),
    ).toBe("这段什么意思");
  });

  it("falls back to the excerpt when the user sent only a file quote", () => {
    expect(
      userMessageNavText({
        text: "",
        mentions: [],
        quotes: [{ path: "/workspace/docs/note.md", excerpt: "视角：平台通用能力建设" }],
      }),
    ).toBe("视角：平台通用能力建设");
  });
});

describe("openableMentionPath", () => {
  it("returns virtual path for workspace mentions", () => {
    expect(
      openableMentionPath({
        kind: "workspace_path",
        id: "/workspace/report.md",
        label: "report.md",
      }),
    ).toBe("/workspace/report.md");
  });

  it("maps legacy host paths into /workspace", () => {
    expect(
      openableMentionPath({
        kind: "workspace_path",
        id: "/data/workspace/users/u1/sessions/web_abc/report.md",
        label: "report.md",
      }),
    ).toBe("/workspace/report.md");
  });

  it("ignores non-file mentions", () => {
    expect(
      openableMentionPath({
        kind: "resource",
        id: "res_1",
        label: "Docs MCP",
      }),
    ).toBeNull();
  });
});

describe("mentionIconUrl", () => {
  it("reconstructs a plugin-pack icon from resource_kind + slug", () => {
    expect(
      mentionIconUrl({
        kind: "resource",
        id: "res_pluginpack01",
        label: "ExampleHub",
        slug: "examplehub",
        resource_kind: "plugin",
      }),
    ).toBe("/api/resources/plugin-packs/examplehub/icon");
  });

  it("leaves connectors without a pack icon", () => {
    expect(
      mentionIconUrl({
        kind: "resource",
        id: "res_notion00001",
        label: "Notion",
        slug: "notion",
        resource_kind: "http_api",
      }),
    ).toBeUndefined();
  });
});
