import { describe, expect, it } from "vitest";
import {
  classifyComposerPaste,
  extractDataTransferFiles,
  isClipboardImageFile,
  type ClipboardDataLike,
  type DataTransferItemLike,
} from "./composerPaste";

function makeClipboard(options: {
  plain?: string;
  html?: string;
  files?: File[];
  items?: DataTransferItemLike[];
}): ClipboardDataLike {
  const data: Record<string, string> = {
    "text/plain": options.plain ?? "",
    "text/html": options.html ?? "",
  };
  return {
    files: options.files ?? [],
    items: options.items ?? [],
    getData: (format: string) => data[format] ?? "",
  };
}

function fileItem(file: File): DataTransferItemLike {
  return {
    kind: "file",
    getAsFile: () => file,
    webkitGetAsEntry: () => ({ isDirectory: false, name: file.name }),
  };
}

function directoryItem(name: string): DataTransferItemLike {
  return {
    kind: "file",
    getAsFile: () => new File([], name),
    webkitGetAsEntry: () => ({ isDirectory: true, name }),
  };
}

function stringItem(): DataTransferItemLike {
  return {
    kind: "string",
    getAsFile: () => null,
  };
}

describe("isClipboardImageFile", () => {
  it("recognizes standard and Office/macOS clipboard image formats", () => {
    expect(isClipboardImageFile(new File(["x"], "image.png", { type: "image/png" }))).toBe(true);
    expect(isClipboardImageFile(new File(["x"], "clip.tiff", { type: "image/tiff" }))).toBe(true);
    expect(isClipboardImageFile(new File(["x"], "clip.bmp", { type: "" }))).toBe(true);
    expect(isClipboardImageFile(new File(["x"], "report.pdf", { type: "application/pdf" }))).toBe(
      false,
    );
    expect(isClipboardImageFile(new File(["x"], "Makefile", { type: "" }))).toBe(false);
  });
});

describe("extractDataTransferFiles", () => {
  it("extracts files from items and skips directory entries", () => {
    const csv = new File(["a,b"], "data.csv", { type: "text/csv" });
    const extracted = extractDataTransferFiles({
      files: [csv, new File([], "folder")],
      items: [fileItem(csv), directoryItem("folder")],
    });
    expect(extracted).toEqual([csv]);
  });

  it("returns empty when items only contain a directory instead of falling back to files", () => {
    const extracted = extractDataTransferFiles({
      files: [new File([], "folder")],
      items: [directoryItem("folder")],
    });
    expect(extracted).toEqual([]);
  });

  it("falls back to files when items only contain string entries", () => {
    const shot = new File(["png"], "image.png", { type: "image/png" });
    const extracted = extractDataTransferFiles({
      files: [shot],
      items: [stringItem()],
    });
    expect(extracted).toEqual([shot]);
  });
});

describe("classifyComposerPaste", () => {
  it("pastes text instead of image when PowerPoint/WPS copies text with a bitmap preview", () => {
    const preview = new File(["png"], "image.png", { type: "image/png" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "复合",
        html: "<html><body><!--StartFragment--><span style='font-size:24pt'>复合</span><!--EndFragment--></body></html>",
        files: [preview],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "text", text: "复合" });
  });

  it("pastes text when PowerPoint copies a text shape whose HTML only embeds an img preview", () => {
    const preview = new File(["png"], "image.png", { type: "image/png" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "复合",
        html: "<html><body><img src='file:///tmp/clip_image001.png' alt='复合'></body></html>",
        files: [preview],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "text", text: "复合" });
  });

  it("pastes normalized TSV text when Excel/WPS Sheets copies cells alongside a table screenshot", () => {
    const preview = new File(["png"], "image.png", { type: "image/png" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "Compound\tIC50\r\nA1\t12.5",
        html: "<table><tr><td>Compound</td><td>IC50</td></tr><tr><td>A1</td><td>12.5</td></tr></table>",
        files: [preview],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "text", text: "Compound\tIC50\nA1\t12.5" });
  });

  it("pastes text when macOS Keynote/Word emits an accompanying image/tiff preview", () => {
    const tiff = new File(["tiff"], "image.tiff", { type: "image/tiff" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "会议纪要要点",
        html: "<p>会议纪要要点</p>",
        files: [tiff],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "text", text: "会议纪要要点" });
  });

  it("pastes text when copying literal 'image.png' text from PowerPoint with HTML markup", () => {
    const preview = new File(["png"], "image.png", { type: "image/png" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "image.png",
        html: "<span>image.png</span>",
        files: [preview],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "text", text: "image.png" });
  });

  it("attaches pure screenshots and charts with empty or whitespace-only text/plain", () => {
    const shot = new File(["png"], "image.png", { type: "image/png" });
    expect(
      classifyComposerPaste(makeClipboard({ plain: "", files: [shot] }), {
        allowAttachments: true,
      }),
    ).toEqual({ kind: "files", files: [shot] });
    expect(
      classifyComposerPaste(makeClipboard({ plain: " \r\n ", files: [shot] }), {
        allowAttachments: true,
      }),
    ).toEqual({ kind: "files", files: [shot] });
  });

  it("attaches browser right-click Copy Image even when HTML has <img> and text/plain holds the image URL or name", () => {
    const img = new File(["png"], "cat.png", { type: "image/png" });
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "",
          html: '<meta charset="utf-8"><img src="https://cdn.example.com/cat.png" alt="cat">',
          files: [img],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [img] });

    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "https://cdn.example.com/cat.png",
          html: '<img src="https://cdn.example.com/cat.png">',
          files: [img],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [img] });

    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "cat.png",
          html: '<img src="https://cdn.example.com/cat.png">',
          files: [img],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [img] });
  });

  it("attaches real non-image files from macOS Finder even though text/plain carries the filename", () => {
    const pdf = new File(["%PDF"], "report.pdf", { type: "application/pdf" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "report.pdf",
        html: "",
        files: [pdf],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "files", files: [pdf] });
  });

  it("attaches single or multiple image files copied from macOS Finder when text/plain equals their names", () => {
    const one = new File(["png"], "image.png", { type: "image/png" });
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "image.png",
          html: "",
          files: [one],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [one] });

    const a = new File(["png"], "实验结果 1.png", { type: "image/png" });
    const b = new File(["jpg"], "b.jpg", { type: "image/jpeg" });
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "file:///Users/alice/%E5%AE%9E%E9%AA%8C%E7%BB%93%E6%9E%9C%201.png\n/Users/alice/b.jpg",
          html: "",
          files: [a, b],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [a, b] });
  });

  it("skips directories when Finder copies an image alongside a folder and still attaches the image", () => {
    const photo = new File(["png"], "photo.png", { type: "image/png" });
    const action = classifyComposerPaste(
      makeClipboard({
        plain: "photo.png\nresults",
        html: "",
        items: [stringItem(), fileItem(photo), directoryItem("results")],
      }),
      { allowAttachments: true },
    );
    expect(action).toEqual({ kind: "files", files: [photo] });
  });

  it("returns noop for directory-only paste without text and extracts file from items when files list is empty", () => {
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "",
          items: [directoryItem("folder")],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "noop" });

    const shot = new File(["png"], "shot.png", { type: "image/png" });
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "",
          files: [],
          items: [fileItem(shot)],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "files", files: [shot] });
  });

  it("respects allowAttachments=false by falling back to text or noop", () => {
    const shot = new File(["png"], "shot.png", { type: "image/png" });
    expect(
      classifyComposerPaste(makeClipboard({ plain: "", files: [shot] }), {
        allowAttachments: false,
      }),
    ).toEqual({ kind: "noop" });

    const pdf = new File(["%PDF"], "report.pdf", { type: "application/pdf" });
    expect(
      classifyComposerPaste(makeClipboard({ plain: "report.pdf", files: [pdf] }), {
        allowAttachments: false,
      }),
    ).toEqual({ kind: "text", text: "report.pdf" });
  });

  it("prevents HTML-only img injection as noop while extracting visible HTML text without CSS when text/plain is absent", () => {
    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "",
          html: '<img src="https://example.com/only.png">',
          files: [],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "noop" });

    expect(
      classifyComposerPaste(
        makeClipboard({
          plain: "",
          html: "<style>p{color:red}</style><p>第一行<br>第二行</p>",
          files: [],
        }),
        { allowAttachments: true },
      ),
    ).toEqual({ kind: "text", text: "第一行\n第二行" });
  });

  it("preserves intentional whitespace-only plain text when no files are on the clipboard", () => {
    expect(
      classifyComposerPaste(makeClipboard({ plain: "    " }), { allowAttachments: true }),
    ).toEqual({ kind: "text", text: "    " });
  });
});
