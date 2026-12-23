// Fails when something that must never ship is in `dist` (Q94): the stand-in server, the demo
// panel, the presenter notes, the role switch, "Try a blocked write", and the screens of later
// lanes. Run after `npm run build`. Each marker is a string a minifier keeps (UI text or an id).
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

// `node scripts/check-dist.mjs [folder]`: the folder defaults to ../dist.
const DIST = (process.argv[2] ? resolve(process.argv[2]) : new URL("../dist", import.meta.url).pathname) + "/";
const MARKERS = [
  "Prototype role",
  "Try a blocked write",
  "Presenter notes",
  "Guided demo",
  "Made-up data",
  "Simulate someone else",
  "Sample CSV",
  "X-Prototype-Role",
  // The real Ask FinHive panel ships (lane ASK-WEB); the canned one and its stand-in answers must not.
  "Questions the mock ledger can answer",
  "I can only answer from the securities in this ledger",
  "Recompute statuses",
  "Awaiting approval queue",
  // Review N9, N10: demo wording and wiring that the first build still carried.
  "names a paid-off security", // the sample CSV's rows
  "2025_01_900", // the sample CSV's deleted id
  "openScreen", // the demo panel's way into the shell
  "setAsk",
  "not mocked",
  "Downloads are blocked in this frame",
];

function* files(dir) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) yield* files(path);
    else yield path;
  }
}

const found = [];
let checked = 0;
for (const path of files(DIST)) {
  if (!/\.(js|css|html|map)$/.test(path)) continue;
  checked += 1;
  const text = readFileSync(path, "utf8");
  for (const marker of MARKERS) if (text.includes(marker)) found.push(`${marker} in ${path.slice(DIST.length)}`);
  if (/mockServer|mockSeed/.test(path)) found.push(`stand-in server file ${path.slice(DIST.length)}`);
}
if (checked === 0) {
  console.error("check-dist: dist is empty. Run `npm run build` first.");
  process.exit(2);
}
if (found.length > 0) {
  console.error(`check-dist: ${found.length} thing(s) that must not ship are in dist:\n  ${found.join("\n  ")}`);
  process.exit(1);
}
console.log(`check-dist: ${checked} files, no stand-in server, demo or later-lane screen in dist.`);
