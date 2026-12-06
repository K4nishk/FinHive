import { describe, expect, it } from "vitest";
import { countGuardedInCsv, guardCell, parseCsv, toCsv } from "./csv";

describe("the formula guard (CWE-1236)", () => {
  // One case per character the brief names: = + - @ tab and CR.
  it.each([
    ["=", "=1+1"],
    ["+", "+91 98765"],
    ["-", "-anil"],
    ["@", "@sum(a1)"],
    ["tab", "\tcmd"],
    ["CR", "\rcmd"],
  ])("puts a leading ' on a cell that starts with %s", (_name, cell) => {
    expect(guardCell(cell)).toBe(`'${cell}`);
  });

  it("leaves everything else alone, including a formula character that is not first", () => {
    expect(guardCell("anil rao")).toBe("anil rao");
    expect(guardCell("a=b")).toBe("a=b");
    expect(guardCell(" =1")).toBe(" =1");
    expect(guardCell(1850000)).toBe("1850000");
    expect(guardCell(null)).toBe("");
    expect(guardCell("")).toBe("");
  });

  it("guards the cell before it is quoted, and quotes a cell with a comma or a quote", () => {
    const csv = toCsv(["name", "note"], [{ name: '=HYPERLINK("x")', note: "a,b" }]);
    expect(csv).toBe('"name","note"\r\n"\'=HYPERLINK(""x"")","a,b"');
  });

  it("counts the cells it guarded", () => {
    const csv = toCsv(["a"], [{ a: "=1" }, { a: "ok" }, { a: "-2" }]);
    expect(countGuardedInCsv(csv)).toBe(2);
  });
});

describe("parseCsv", () => {
  it("reads quoted cells with commas, doubled quotes and line breaks", () => {
    expect(parseCsv('a,b\r\n"x, y","say ""hi""\nthere"\r\n')).toEqual([
      ["a", "b"],
      ["x, y", 'say "hi"\nthere'],
    ]);
  });

  it("reads back what toCsv wrote", () => {
    const rows = [{ a: "plain", b: 'q"uote' }];
    expect(parseCsv(toCsv(["a", "b"], rows))).toEqual([
      ["a", "b"],
      ["plain", 'q"uote'],
    ]);
  });

  it("drops blank lines and a byte order mark", () => {
    expect(parseCsv("﻿a,b\n\n1,2\n")).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
  });
});
