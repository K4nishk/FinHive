// CSV in and out. The export guard follows CWE-1236 (CSV injection): a cell that a spreadsheet
// would read as a formula gets a leading apostrophe. W-I's shared writer does the same on the server.

const FORMULA_START = /^[=+\-@\t\r]/;

/** A leading `'` on a cell that starts with = + - @ tab or CR. */
export function guardCell(value: unknown): string {
  const text = value == null ? "" : String(value);
  return FORMULA_START.test(text) ? `'${text}` : text;
}

function quote(text: string): string {
  return `"${text.replace(/"/g, '""')}"`;
}

/** The guarded, quoted CSV the export serves. Rows end with CRLF (RFC 4180). */
export function toCsv(columns: readonly string[], rows: readonly Record<string, unknown>[]): string {
  const lines = rows.map((row) => columns.map((column) => quote(guardCell(row[column]))).join(","));
  return [columns.map(quote).join(","), ...lines].join("\r\n");
}

/** How many cells the guard changed: shown beside the export so the owner can see it worked. */
export function countGuarded(columns: readonly string[], rows: readonly Record<string, unknown>[]): number {
  let count = 0;
  for (const row of rows) for (const column of columns) if (FORMULA_START.test(String(row[column] ?? ""))) count += 1;
  return count;
}

/** A small RFC 4180 reader: quoted cells, doubled quotes, commas and line breaks inside quotes. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let inQuotes = false;
  const source = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  for (let i = 0; i < source.length; i += 1) {
    const char = source[i]!;
    if (inQuotes) {
      if (char === '"' && source[i + 1] === '"') {
        cell += '"';
        i += 1;
      } else if (char === '"') {
        inQuotes = false;
      } else {
        cell += char;
      }
    } else if (char === '"') {
      inQuotes = true;
    } else if (char === ",") {
      row.push(cell);
      cell = "";
    } else if (char === "\n" || char === "\r") {
      if (char === "\r" && source[i + 1] === "\n") i += 1;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += char;
    }
  }
  if (cell !== "" || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows.filter((r) => !(r.length === 1 && r[0] === ""));
}

/** Cells in a finished CSV that carry the guard: an apostrophe, then a formula character. */
export function countGuardedInCsv(csv: string): number {
  return parseCsv(csv)
    .slice(1)
    .reduce((n, row) => n + row.filter((cell) => /^'[=+\-@\t\r]/.test(cell)).length, 0);
}

/** True where a real download can work: not inside the artifact frame, which blocks downloads. */
export function canDownload(): boolean {
  try {
    return window.self === window.top;
  } catch {
    return false;
  }
}
