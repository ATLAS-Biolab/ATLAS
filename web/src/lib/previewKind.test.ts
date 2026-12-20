import { describe, expect, it } from "vitest";
import {
  extensionFromPath,
  previewKindFromPath,
  previewKindLabel,
  proteinFormatFromExt,
  usesRawBinary,
  usesDirectRawUrl,
  usesStreamableMedia,
  usesTextPreview,
  isQuotablePreviewKind,
} from "@/lib/previewKind";

describe("previewKindFromPath", () => {
  it("classifies markdown and html", () => {
    expect(previewKindFromPath("notes.md")).toBe("markdown");
    expect(previewKindFromPath("README.markdown")).toBe("markdown");
    expect(previewKindFromPath("page.html")).toBe("html");
    expect(previewKindFromPath("diagram.SVG")).toBe("svg");
  });

  it("classifies images and protein structures", () => {
    expect(previewKindFromPath("a.PNG")).toBe("image");
    expect(previewKindFromPath("plot.svg")).toBe("svg");
    expect(previewKindFromPath("mol.pdb")).toBe("protein");
    expect(previewKindFromPath("x.cif")).toBe("protein");
    expect(previewKindFromPath("lig.mol2")).toBe("protein");
    expect(previewKindFromPath("dock.pdbqt")).toBe("protein");
    expect(previewKindFromPath("em.mrc")).toBe("protein");
  });

  it("classifies biological sequence files", () => {
    expect(previewKindFromPath("gene.fasta")).toBe("sequence");
    expect(previewKindFromPath("gene.fa")).toBe("sequence");
    expect(previewKindFromPath("genome.fna")).toBe("sequence");
    expect(previewKindFromPath("cds.ffn")).toBe("sequence");
    expect(previewKindFromPath("prot.faa")).toBe("sequence");
  });

  it("classifies pdf office and media", () => {
    expect(previewKindFromPath("report.pdf")).toBe("pdf");
    expect(previewKindFromPath("doc.docx")).toBe("docx");
    expect(previewKindFromPath("sheet.xlsx")).toBe("excel");
    expect(previewKindFromPath("sheet.xls")).toBe("excel");
    expect(previewKindFromPath("data.csv")).toBe("csv");
    expect(previewKindFromPath("data.tsv")).toBe("csv");
    expect(previewKindFromPath("data.tab")).toBe("csv");
    expect(previewKindFromPath("deck.pptx")).toBe("pptx");
    expect(previewKindFromPath("clip.mp4")).toBe("video");
    expect(previewKindFromPath("clip.webm")).toBe("video");
    expect(previewKindFromPath("clip.mov")).toBe("video");
    expect(previewKindFromPath("track.mp3")).toBe("audio");
    expect(previewKindFromPath("track.wav")).toBe("audio");
    expect(previewKindFromPath("track.m4a")).toBe("audio");
    expect(previewKindFromPath("track.ogg")).toBe("audio");
  });

  it("marks legacy office as unsupported", () => {
    expect(previewKindFromPath("old.doc")).toBe("unsupported_office");
    expect(previewKindFromPath("old.ppt")).toBe("unsupported_office");
    expect(previewKindFromPath("old.pps")).toBe("unsupported_office");
  });

  it("marks archives and opaque binaries as binary (no text/raw preview)", () => {
    expect(previewKindFromPath("bundle.zip")).toBe("binary");
    expect(previewKindFromPath("log.gz")).toBe("binary");
    expect(previewKindFromPath("archive.tar.gz")).toBe("binary");
    expect(previewKindFromPath("model.safetensors")).toBe("binary");
    expect(previewKindFromPath("weights.pkl")).toBe("binary");
  });

  it("allows listed text/code and known text basenames", () => {
    expect(previewKindFromPath("main.py")).toBe("text");
    expect(previewKindFromPath("data.json")).toBe("text");
    expect(previewKindFromPath("script.R")).toBe("text");
    expect(previewKindFromPath("notes.xml")).toBe("text");
    expect(previewKindFromPath("Makefile")).toBe("text");
    expect(previewKindFromPath("Dockerfile")).toBe("text");
  });

  it("does not treat unknown or unreadable binaries as text", () => {
    expect(previewKindFromPath("scan.tif")).toBe("binary");
    expect(previewKindFromPath("scan.tiff")).toBe("binary");
    expect(previewKindFromPath("photo.heic")).toBe("binary");
    expect(previewKindFromPath("mystery.bin")).toBe("binary");
    expect(previewKindFromPath("noext")).toBe("binary");
    expect(previewKindFromPath(null)).toBe("binary");
  });
});

describe("usesRawBinary", () => {
  it("is true for binary preview kinds", () => {
    for (const kind of ["image", "protein", "pdf", "docx", "excel", "pptx", "video", "audio"] as const) {
      expect(usesRawBinary(kind)).toBe(true);
    }
  });

  it("is false for text-like and non-preview kinds", () => {
    for (const kind of ["markdown", "html", "svg", "text", "csv", "unsupported_office", "binary"] as const) {
      expect(usesRawBinary(kind)).toBe(false);
    }
  });
});

describe("previewKindLabel", () => {
  it("labels common preview kinds for the path row", () => {
    expect(previewKindLabel("markdown")).toBe("Markdown");
    expect(previewKindLabel("html")).toBe("HTML");
    expect(previewKindLabel("text")).toBe("Text");
    expect(previewKindLabel("binary")).toBe("");
  });
});

describe("usesTextPreview", () => {
  it("is true only for kinds whose text the parent fetches", () => {
    expect(usesTextPreview("text")).toBe(true);
    expect(usesTextPreview("markdown")).toBe(true);
    expect(usesTextPreview("csv")).toBe(true);
    expect(usesTextPreview("sequence")).toBe(true);
    expect(usesTextPreview("binary")).toBe(false);
    expect(usesTextPreview("html")).toBe(false);
    expect(usesTextPreview("svg")).toBe(false);
    expect(usesTextPreview("image")).toBe(false);
    expect(usesTextPreview("unsupported_office")).toBe(false);
  });
});

describe("isQuotablePreviewKind", () => {
  it("allows markdown, text, pdf, word, pptx, and html", () => {
    expect(isQuotablePreviewKind("markdown")).toBe(true);
    expect(isQuotablePreviewKind("text")).toBe(true);
    expect(isQuotablePreviewKind("pdf")).toBe(true);
    expect(isQuotablePreviewKind("docx")).toBe(true);
    expect(isQuotablePreviewKind("pptx")).toBe(true);
    expect(isQuotablePreviewKind("html")).toBe(true);
  });

  it("skips media, sheets, and opaque binaries", () => {
    expect(isQuotablePreviewKind("csv")).toBe(false);
    expect(isQuotablePreviewKind("excel")).toBe(false);
    expect(isQuotablePreviewKind("image")).toBe(false);
    expect(isQuotablePreviewKind("svg")).toBe(false);
    expect(isQuotablePreviewKind("binary")).toBe(false);
    expect(isQuotablePreviewKind("unsupported_office")).toBe(false);
  });
});

describe("usesStreamableMedia", () => {
  it("is true only for video and audio", () => {
    expect(usesStreamableMedia("video")).toBe(true);
    expect(usesStreamableMedia("audio")).toBe(true);
    expect(usesStreamableMedia("image")).toBe(false);
    expect(usesStreamableMedia("pdf")).toBe(false);
  });
});

describe("usesDirectRawUrl", () => {
  it("covers progressive preview kinds", () => {
    for (const kind of ["video", "audio", "image", "pdf", "protein", "excel"] as const) {
      expect(usesDirectRawUrl(kind)).toBe(true);
    }
    // Parsers that would re-download a URL on every re-render get one ArrayBuffer.
    expect(usesDirectRawUrl("docx")).toBe(false);
    expect(usesDirectRawUrl("pptx")).toBe(false);
    expect(usesDirectRawUrl("binary")).toBe(false);
  });
});

describe("helpers", () => {
  it("parses extension case-insensitively and compound archives", () => {
    expect(extensionFromPath("Dir/File.PDF")).toBe("pdf");
    expect(extensionFromPath("a.tar.gz")).toBe("tar.gz");
    expect(extensionFromPath("a.gz")).toBe("gz");
  });

  it("maps protein formats", () => {
    expect(proteinFormatFromExt("cif")).toBe("mmcif");
    expect(proteinFormatFromExt("mmcif")).toBe("mmcif");
    expect(proteinFormatFromExt("mol")).toBe("mol");
    expect(proteinFormatFromExt("sdf")).toBe("sdf");
    expect(proteinFormatFromExt("pdb")).toBe("pdb");
  });
});
