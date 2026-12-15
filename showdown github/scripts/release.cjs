// Publie une nouvelle version d'IAASUKA Next :
//   npm run release                      -> 1.0.0 -> 1.0.1
//   npm run release -- minor             -> 1.0.1 -> 1.1.0
//   npm run release -- 2.0.0 "Notes..."  -> version precise + notes
// Les applications installees proposent ensuite « Installer et redemarrer ».
const fs = require("node:fs");
const path = require("node:path");
const { execSync, execFileSync } = require("node:child_process");

const ROOT = path.join(__dirname, "..");
const RELEASE = path.join(ROOT, "release");
const run = (cmd, opts = {}) => {
  console.log(`\n> ${cmd}`);
  execSync(cmd, { stdio: "inherit", cwd: ROOT, ...opts });
};
const gh = fs.existsSync("C:\Program Files\GitHub CLI\gh.exe") ? "C:\Program Files\GitHub CLI\gh.exe" : "gh";

// 1. Version
const pkgFile = path.join(ROOT, "package.json");
const pkg = JSON.parse(fs.readFileSync(pkgFile, "utf8"));
const arg = process.argv[2] || "patch";
const notes = process.argv[3] || "";
const [ma, mi, pa] = pkg.version.split(".").map(Number);
const version = /^\d+\.\d+\.\d+$/.test(arg) ? arg
  : arg === "major" ? `${ma + 1}.0.0`
  : arg === "minor" ? `${ma}.${mi + 1}.0`
  : `${ma}.${mi}.${pa + 1}`;
pkg.version = version;
fs.writeFileSync(pkgFile, JSON.stringify(pkg, null, 2) + "\n");
console.log(`Version ${version}`);

// 2. Construction
run("node scripts/build-app.cjs");

// 3. Archive pour la mise a jour depuis l'application
const zipName = `IAASUKA-${version}-win.zip`;
const zip = path.join(RELEASE, zipName);
fs.rmSync(zip, { force: true });
// tar de Windows (bsdtar, sait faire des .zip) : le tar GNU de Git Bash ne comprend pas « C:\ ».
const tar = process.platform === "win32" ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe") : "tar";
run(`"${tar}" -a -c -f "${zip}" -C "${path.join(RELEASE, "win-unpacked")}" .`);
const setup = path.join(RELEASE, `IAASUKA-Next-Setup-${version}.exe`);

// 4. Commit + publication GitHub
run(`git add package.json package-lock.json`);
try { run(`git commit -m "Version ${version}"`); } catch { /* rien a committer */ }
run(`git tag v${version}`);
run(`git push`);
run(`git push origin v${version}`);
execFileSync(gh, [
  "release", "create", `v${version}`, setup, zip,
  "--title", `IAASUKA Next ${version}`,
  "--notes", notes || `IAASUKA Next ${version}`,
], { stdio: "inherit", cwd: ROOT });

// 5. Nettoyage des anciennes versions locales
for (const f of fs.readdirSync(RELEASE)) {
  const m = f.match(/^IAASUKA(?:-Next-Setup)?-(\d+\.\d+\.\d+)(?:-win)?\.(?:exe|zip|exe\.blockmap)$/);
  if (m && m[1] !== version) fs.rmSync(path.join(RELEASE, f), { force: true });
}
console.log(`\n✓ IAASUKA Next ${version} publiée. Les applications installées proposeront la mise à jour.`);
