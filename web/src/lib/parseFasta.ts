export interface FastaRecord {
  name: string;
  seq: string;
}

/** Parse the first FASTA record (seqviz is single-sequence). */
export function parseFirstFastaRecord(text: string): FastaRecord {
  const lines = text.trim().split(/\r?\n/);
  let name = "Sequence";
  let seq = "";
  let started = false;

  for (const line of lines) {
    if (line.startsWith(">")) {
      if (started && seq) break;
      name = line.slice(1).trim().split(/\s+/)[0] || "Sequence";
      started = true;
      continue;
    }
    if (started) seq += line.trim();
  }

  if (!started && text.trim()) {
    // Plain sequence without header
    seq = text.replace(/\s+/g, "");
  }

  return { name, seq };
}
