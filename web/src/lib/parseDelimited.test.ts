import { describe, expect, it } from "vitest";
import {
  columnLetter,
  delimiterFromPath,
  parseDelimitedText,
} from "@/lib/parseDelimited";

describe("parseDelimitedText", () => {
  it("parses simple csv with header", () => {
    const table = parseDelimitedText("a,b,c\n1,2,3\n4,5,6");
    expect(table.headers).toEqual(["a", "b", "c"]);
    expect(table.rows).toEqual([
      ["1", "2", "3"],
      ["4", "5", "6"],
    ]);
    expect(table.totalRows).toBe(2);
  });

  it("handles quoted commas and escaped quotes", () => {
    const table = parseDelimitedText('name,note\n"Doe, Jane","say ""hi"""\n');
    expect(table.headers).toEqual(["name", "note"]);
    expect(table.rows).toEqual([["Doe, Jane", 'say "hi"']]);
  });

  it("parses tsv", () => {
    const table = parseDelimitedText("a\tb\n1\t2", "\t");
    expect(table.headers).toEqual(["a", "b"]);
    expect(table.rows).toEqual([["1", "2"]]);
  });

  it("strips bom and pads short rows", () => {
    const table = parseDelimitedText("\uFEFFa,b,c\n1,2");
    expect(table.headers).toEqual(["a", "b", "c"]);
    expect(table.rows[0]).toEqual(["1", "2", ""]);
  });

  it("truncates large tables", () => {
    const lines = ["h1,h2", ...Array.from({ length: 50 }, (_, i) => `${i},x`)];
    const table = parseDelimitedText(lines.join("\n"), ",", { maxRows: 10 });
    expect(table.rows).toHaveLength(10);
    expect(table.truncatedRows).toBe(true);
    expect(table.totalRows).toBe(50);
  });

  it("counts rows and columns past the caps without keeping them", () => {
    const lines = ["h1,h2", "a,b", "", "c,d,e,f", "g"];
    const table = parseDelimitedText(`${lines.join("\r\n")}\r\n`, ",", { maxRows: 1, maxCols: 2 });
    expect(table.rows).toEqual([["a", "b"]]);
    expect(table.totalRows).toBe(3);
    expect(table.totalCols).toBe(4);
    expect(table.truncatedCols).toBe(true);
  });

  it("keeps quoted newlines, trailing empty fields and unterminated quotes", () => {
    const table = parseDelimitedText('a,b,c\n"x\ny",,\n"open,end');
    expect(table.rows).toEqual([
      ["x\ny", "", ""],
      ["open,end", "", ""],
    ]);
    expect(table.totalCols).toBe(3);
  });

  it("skips blank lines but keeps a lone empty header", () => {
    expect(parseDelimitedText("a\n\n\nb\n").rows).toEqual([["b"]]);
    expect(parseDelimitedText("\n1").headers).toEqual([""]);
  });
});

describe("columnLetter", () => {
  it("maps indexes to excel letters", () => {
    expect(columnLetter(0)).toBe("A");
    expect(columnLetter(25)).toBe("Z");
    expect(columnLetter(26)).toBe("AA");
  });
});

describe("delimiterFromPath", () => {
  it("picks tab for tsv", () => {
    expect(delimiterFromPath("a.tsv")).toBe("\t");
    expect(delimiterFromPath("a.CSV")).toBe(",");
  });
});
