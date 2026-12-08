// Construit l'application Windows : release/IAASUKA-Next-Setup-<version>.exe et release/win-unpacked/
const fs = require("node:fs");
const path = require("node:path");
const { execSync } = require("node:child_process");

const ROOT = path.join(__dirname, "..");
const SHOWDOWN = path.join(ROOT, "runtime", "pokemon-showdown");
const run = (cmd, cwd = ROOT) => {
  console.log(`\n> ${cmd}`);
  execSync(cmd, { stdio: "inherit", cwd });
};

// 1. Serveur TypeScript -> dist/
fs.rmSync(path.join(ROOT, "dist"), { recursive: true, force: true });
run("npx tsc -p tsconfig.json");

// 2. Showdown precompile (l'app le lance avec --skip-build, sans Node installe)
if (!fs.existsSync(path.join(SHOWDOWN, "node_modules"))) run("npm install --no-audit --no-fund", SHOWDOWN);
run(`"${process.execPath}" build`, SHOWDOWN);
// Calculateur de degats (reflexes du bot en ligne)
const CALC = path.join(ROOT, "runtime", "calc");
if (!fs.existsSync(path.join(CALC, "node_modules", "@smogon", "calc"))) run("npm install --no-audit --no-fund", CALC);
const cfg = path.join(SHOWDOWN, "config", "config.js");
if (!fs.existsSync(cfg)) fs.copyFileSync(path.join(SHOWDOWN, "config", "config-example.js"), cfg);

// 3. Cerveau livre avec l'application
const seed = path.join(ROOT, "seed-models");
fs.rmSync(seed, { recursive: true, force: true });
fs.mkdirSync(seed, { recursive: true });
const models = path.join(ROOT, "runtime", "models");
for (const f of ["iaasuka_v3_best.pt", "iaasuka_v3_best.pt.json"]) {
  const src = path.join(models, f);
  if (fs.existsSync(src)) fs.copyFileSync(src, path.join(seed, f));
  else console.warn(`! ${f} absent : l'application partira sans cerveau entraine`);
}

// 4. Installeur
fs.rmSync(path.join(ROOT, "release", "win-unpacked"), { recursive: true, force: true });
run("npx electron-builder --win nsis --x64 --publish never");
console.log("\n✓ Application construite dans release/");
