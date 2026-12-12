// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (chat-widget/build.mjs)
//   Purpose   : esbuild script producing the minified IIFE bundle, a readable bundle and the ESM
//               sanitizer used by tests.
//   Data flow : DF-0 (build)
//   Input     : src/*.ts
//   Output    : dist/*.js
//   Used by   : npm run build (admin-frontend image)
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { build } from "esbuild";
import { mkdirSync } from "node:fs";

mkdirSync("dist", { recursive: true });
const common = { entryPoints: ["src/index.ts"], bundle: true, format: "iife", target: ["es2020"], legalComments: "none" };
await build({ ...common, outfile: "dist/pmij-chat-widget.min.js", minify: true, sourcemap: true });
await build({ ...common, outfile: "dist/pmij-chat-widget.js", minify: false });
// ESM build of the markdown sanitizer for unit tests
await build({ entryPoints: ["src/markdown.ts"], bundle: true, format: "esm", outfile: "dist/markdown.mjs", platform: "neutral" });
console.log("built dist/pmij-chat-widget.min.js");
