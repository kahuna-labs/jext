import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve, join } from "node:path";
import { createHash } from "node:crypto";
import { build } from "esbuild";

const args = process.argv.slice(2);
let output = "dist";
if (args.length === 2 && args[0] === "--outDir") output = args[1];
else if (args.length !== 0) throw new Error("Usage: npm run build -- [--outDir directory]");

const outDir = resolve(output);
const html = await readFile("index.html", "utf8");
const entry = '<script type="module" src="/frontend/main.tsx"></script>';
if (!html.includes(entry)) throw new Error("Browser entrypoint is missing from index.html");
await mkdir(join(outDir, "assets"), { recursive: true });
const result = await build({
  entryPoints: ["frontend/main.tsx"],
  outfile: join(outDir, "assets", "main.js"),
  bundle: true,
  minify: true,
  format: "esm",
  target: "es2020",
  define: { "process.env.NODE_ENV": '"production"' },
  write: false,
});
if (result.outputFiles.length !== 1) throw new Error("Unexpected browser build outputs");
const javascript = result.outputFiles[0].contents;
const hash = createHash("sha256").update(javascript).digest("hex").slice(0, 12);
const asset = `main-${hash}.js`;
await writeFile(join(outDir, "assets", asset), javascript);
await writeFile(join(outDir, "index.html"), html.replace(entry, `<script type="module" src="/assets/${asset}"></script>`));
console.log(`Built browser application in ${outDir}`);
