import { describe, expect, it } from "vitest";
import {
  extensionOf,
  fileTypeArtwork,
  fileTypeBadge,
  fileTypeIcon,
  fileTypeToneClass,
} from "@/lib/fileTypeIcon";

describe("fileTypeIcon", () => {
  it("maps office and pdf with badges", () => {
    expect(fileTypeIcon("a.pdf")).toMatchObject({ name: "i-pdf", tone: "pdf", badge: "PDF" });
    expect(fileTypeIcon("a.docx")).toMatchObject({ tone: "word", badge: "DOC" });
    expect(fileTypeIcon("a.xlsx")).toMatchObject({ tone: "excel", badge: "XLS" });
    expect(fileTypeIcon("a.pptx")).toMatchObject({ tone: "ppt", badge: "PPT" });
    expect(fileTypeBadge("report.docx")).toBe("DOC");
    expect(fileTypeBadge("sheet.xlsx")).toBe("XLS");
    expect(fileTypeBadge("deck.pptx")).toBe("PPT");
    expect(fileTypeBadge("paper.pdf")).toBe("PDF");
  });

  it("maps media archive and science badges", () => {
    expect(fileTypeBadge("clip.mp4")).toBe("MP4");
    expect(fileTypeBadge("pack.zip")).toBe("ZIP");
    expect(fileTypeBadge("mol.pdb")).toBe("PDB");
    expect(fileTypeBadge("page.html")).toBe("HTML");
  });

  it("maps R and XML to dedicated glyphs", () => {
    expect(fileTypeIcon("script.R")).toMatchObject({ name: "i-rlang", tone: "code", badge: "R" });
    expect(fileTypeIcon("notes.rmd")).toMatchObject({ name: "i-rlang", badge: "RMD" });
    expect(fileTypeIcon("p2y14_pubmed_abs.xml")).toMatchObject({
      name: "i-xml",
      tone: "data",
      badge: "XML",
    });
    expect(fileTypeIcon("project_state.json")).toMatchObject({
      name: "i-json",
      tone: "data",
      badge: "JSON",
    });
  });

  it("does not badge ordinary code by default tone policy", () => {
    // code tone is intentionally not in BADGE_TONES to reduce noise
    expect(fileTypeBadge("main.py")).toBeNull();
    expect(fileTypeIcon("main.py").badge).toBe("PY");
  });

  it("falls back for unknown extensions", () => {
    expect(fileTypeIcon("mystery.bin")).toEqual({ name: "i-file", tone: "neutral" });
    expect(fileTypeBadge("mystery.bin")).toBeNull();
  });

  it("reads extension from path basename", () => {
    expect(extensionOf("/workspace/docs/Report.PDF")).toBe("pdf");
    expect(fileTypeToneClass("/workspace/a.docx")).toBe("ft-word");
  });

  it("maps file families to their approved artwork", () => {
    for (const [filename, art] of [
      ["paper.pdf", "pdf"],
      ["deck.pptx", "ppt"],
      ["notes.mdx", "md"],
      ["report.docm", "word"],
      ["data.csv", "sheet"],
      ["index.html", "html"],
      ["archive.htm", "html"],
      ["config.json", "json"],
      ["events.jsonl", "json"],
      ["photo.png", "image"],
      ["portrait.jpg", "image"],
      ["diagram.svg", "image"],
      ["icon.ico", "image"],
      ["main.py", "code"],
      ["app.tsx", "code"],
      ["style.css", "code"],
      ["run.sh", "terminal"],
      ["analysis.rmd", "r"],
      ["query.sql", "db"],
      ["table.parquet", "db"],
      ["config.xml", "xml"],
      ["schema.xsd", "xml"],
      ["settings.yml", "layers"],
      ["volume.mrc", "layers"],
      ["clip.mp4", "video"],
      ["sound.flac", "audio"],
      ["package.zip", "archive"],
      ["structure.pdb", "mol"],
      ["model.cif", "mol"],
      ["sequence.fasta", "fasta"],
      ["protein.faa", "fasta"],
      ["notes.txt", "text"],
      ["draft.rtf", "text"],
      ["unknown.bin", "file"],
    ]) {
      expect(fileTypeArtwork(filename)).toBe(`/file-icons/${art}.svg`);
    }
    expect(fileTypeBadge("style.css")).toBe("CSS");
    expect(fileTypeBadge("volume.mrc")).toBe("MRC");
    expect(fileTypeBadge("clip.mp4")).toBe("MP4");
  });
});
