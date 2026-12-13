/* Build extension dengan esbuild (bundle CJS, external vscode). */
const esbuild = require("esbuild");

const watch = process.argv.includes("--watch");
const options = {
  entryPoints: ["src/extension.ts"],
  bundle: true,
  outfile: "dist/extension.js",
  external: ["vscode"],
  format: "cjs",
  platform: "node",
  target: "node18",
  sourcemap: true,
  minify: false,
  logLevel: "info",
};

(async () => {
  if (watch) {
    const ctx = await esbuild.context(options);
    await ctx.watch();
    console.log("[agentworkbench] watching...");
  } else {
    await esbuild.build(options);
    console.log("[agentworkbench] build done");
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});