import { describe, expect, it } from "vitest";
import { parseFirstFastaRecord } from "@/lib/parseFasta";

describe("parseFirstFastaRecord", () => {
  it("parses a single FASTA record", () => {
    const rec = parseFirstFastaRecord(">seq1 desc\nATGC\nTTAA\n");
    expect(rec).toEqual({ name: "seq1", seq: "ATGCTTAA" });
  });

  it("keeps only the first record in multi-FASTA", () => {
    const rec = parseFirstFastaRecord(">a\nAAA\n>b\nGGG\n");
    expect(rec).toEqual({ name: "a", seq: "AAA" });
  });

  it("accepts plain sequence without header", () => {
    const rec = parseFirstFastaRecord("atgc tt\n");
    expect(rec.name).toBe("Sequence");
    expect(rec.seq).toBe("atgctt");
  });
});
