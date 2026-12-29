// Makes the guided demo as ONE .html file: the real screens on the stand-in server, with made-up
// data. It opens with a double-click, needs no internet and cannot send anything (its policy
// refuses every connection). `node scripts/build-demo-file.mjs [file]`, default ../FinHive-Demo.html.
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

process.env.VITE_API_MOCK = "1";
process.env.VITE_DEMO_FILE = "1";
const { build } = await import("vite");
const root = fileURLToPath(new URL("..", import.meta.url));
const target = resolve(process.argv[2] ?? join(root, "..", "FinHive-Demo.html"));
const outDir = mkdtempSync(join(tmpdir(), "finhive-demo-"));

const POLICY = [
  "default-src 'none'",
  "script-src 'unsafe-inline'",
  "style-src 'unsafe-inline'",
  "img-src data: blob:",
  "font-src data:",
  "form-action 'none'",
  "base-uri 'none'",
].join("; ");

try {
  await build({
    root,
    logLevel: "error",
    build: {
      outDir,
      emptyOutDir: true,
      cssCodeSplit: false,
      assetsInlineLimit: 1e8,
      chunkSizeWarningLimit: 1e5,
      rollupOptions: { output: { inlineDynamicImports: true } },
    },
  });
  const assets = readdirSync(join(outDir, "assets"));
  const read = (end) => {
    const found = assets.filter((name) => name.endsWith(end));
    if (found.length !== 1) throw new Error(`expected one ${end} file, found ${found.length}`);
    return readFileSync(join(outDir, "assets", found[0]), "utf8");
  };
  const css = read(".css").replaceAll("</style", "<\\/style");
  const js = read(".js").replaceAll("</script", "<\\/script").replaceAll("<!--", "\\x3C!--");
  writeFileSync(
    target,
    `<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta http-equiv="Content-Security-Policy" content="${POLICY}" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>FinHive demo (made-up data)</title>
<style>${css}</style>
</head>
<body>
<div id="root"></div>
<script type="module">${js}</script>
</body>
</html>
`,
  );
  console.log(`${target}: ${Math.round(readFileSync(target).length / 1024)} KB`);
} finally {
  rmSync(outDir, { recursive: true, force: true });
}
