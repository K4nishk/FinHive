// No message a person reads ends in an HTTP code: "(403)" tells an owner nothing.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, it } from "vitest";

const files = (readdirSync("src", { recursive: true }) as string[]).filter(
  // demo/ holds notes for developers, and it is not in web/dist (check-dist.mjs)
  (name) => /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && !name.startsWith("demo"),
);

it("no text in the app shows an HTTP code in brackets", () => {
  expect(files.length).toBeGreaterThan(50);
  const found = files.flatMap((name) =>
    readFileSync(join("src", name), "utf8")
      .split("\n")
      .filter((line) => !/^\s*(\/\/|\*|\/\*)/.test(line) && /["'`].*\((4|5)\d\d\).*["'`]/.test(line))
      .map((line) => `${name}: ${line.trim()}`),
  );
  expect(found).toEqual([]);
});
