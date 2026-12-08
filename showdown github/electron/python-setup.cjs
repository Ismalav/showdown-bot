// Installe (une seule fois) un Python autonome + PyTorch pour le moteur IA.
// Emplacement : %LOCALAPPDATA%\IAASUKA\python — hors du dossier de l'application,
// donc conserve lors des mises a jour.
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const { spawn } = require("node:child_process");

const PY_VERSION = "3.11.9";
const PY_ZIP_URL = `https://www.python.org/ftp/python/${PY_VERSION}/python-${PY_VERSION}-embed-amd64.zip`;
const GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py";
const TORCH_INDEX = "https://download.pytorch.org/whl/cpu";

function pythonHome() {
  const base = process.env.LOCALAPPDATA || path.join(require("node:os").homedir(), "AppData", "Local");
  return path.join(base, "IAASUKA", "python");
}

function pythonExe() {
  return path.join(pythonHome(), "python.exe");
}

function requirementsHash(requirementsFile) {
  return crypto.createHash("sha1").update(fs.readFileSync(requirementsFile)).digest("hex").slice(0, 12);
}

function isReady(requirementsFile) {
  const marker = path.join(pythonHome(), `deps-${requirementsHash(requirementsFile)}.ok`);
  return fs.existsSync(pythonExe()) && fs.existsSync(marker);
}

async function download(url, dest, onProgress) {
  const res = await fetch(url, { headers: { "User-Agent": "IAASUKA-Next" } });
  if (!res.ok || !res.body) throw new Error(`Téléchargement impossible (${res.status}) : ${url}`);
  const total = Number(res.headers.get("content-length") || 0);
  let got = 0;
  const tmp = dest + ".part";
  const out = fs.createWriteStream(tmp);
  for await (const chunk of res.body) {
    got += chunk.length;
    if (!out.write(chunk)) await new Promise((r) => out.once("drain", r));
    if (total) onProgress?.(got / total);
  }
  await new Promise((r, j) => out.end((e) => (e ? j(e) : r())));
  fs.renameSync(tmp, dest);
}

function run(cmd, args, onLine, opts = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { windowsHide: true, ...opts });
    let tail = [];
    const feed = (buf) => {
      for (const line of buf.toString("utf8").split(/\r?\n/)) {
        if (!line.trim()) continue;
        tail.push(line);
        if (tail.length > 30) tail.shift();
        onLine?.(line);
      }
    };
    child.stdout?.on("data", feed);
    child.stderr?.on("data", feed);
    child.on("error", reject);
    child.on("exit", (code) =>
      code === 0 ? resolve() : reject(new Error(`${path.basename(cmd)} a échoué (code ${code})\n${tail.join("\n")}`)),
    );
  });
}

/**
 * report({ step, message, progress }) : progress entre 0 et 1 (ou undefined).
 */
async function ensurePython(requirementsFile, report = () => {}) {
  if (isReady(requirementsFile)) return pythonExe();
  const home = pythonHome();
  fs.mkdirSync(home, { recursive: true });

  if (!fs.existsSync(pythonExe())) {
    report({ step: 1, message: `Téléchargement de Python ${PY_VERSION}…`, progress: 0 });
    const zip = path.join(home, "..", "python-embed.zip");
    await download(PY_ZIP_URL, zip, (p) => report({ step: 1, message: `Téléchargement de Python ${PY_VERSION}…`, progress: p }));
    report({ step: 1, message: "Extraction de Python…" });
    await run("tar", ["-xf", zip, "-C", home]);
    fs.rmSync(zip, { force: true });

    // Le Python "embarqué" ignore les paquets installés tant qu'on n'active pas site.
    const pth = fs.readdirSync(home).find((f) => /^python\d+\._pth$/.test(f));
    if (pth) {
      const file = path.join(home, pth);
      let text = fs.readFileSync(file, "utf8").replace(/^#\s*import site/m, "import site");
      if (!text.includes("Lib\\site-packages")) text += "\nLib\\site-packages\n";
      fs.writeFileSync(file, text);
    }
  }

  const env = { ...process.env, PYTHONIOENCODING: "utf-8", PIP_DISABLE_PIP_VERSION_CHECK: "1" };
  if (!fs.existsSync(path.join(home, "Scripts", "pip.exe")) && !fs.existsSync(path.join(home, "Lib", "site-packages", "pip"))) {
    report({ step: 2, message: "Installation de pip…" });
    const getPip = path.join(home, "get-pip.py");
    await download(GET_PIP_URL, getPip);
    await run(pythonExe(), [getPip, "--no-warn-script-location"], null, { env });
    fs.rmSync(getPip, { force: true });
  }

  let lastPct = 0;
  const pipLine = (label) => (line) => {
    const m = line.match(/(Downloading|Collecting|Installing)\s+(\S+)/);
    if (m) report({ step: 3, message: `${label} — ${m[1]} ${m[2]}`.slice(0, 140), progress: undefined });
    const pct = line.match(/(\d+(?:\.\d+)?)\/(\d+(?:\.\d+)?) MB/);
    if (pct) {
      const p = Number(pct[1]) / Number(pct[2]);
      if (Math.abs(p - lastPct) > 0.02) {
        lastPct = p;
        report({ step: 3, message: label, progress: p });
      }
    }
  };
  report({ step: 3, message: "Installation de PyTorch (≈ 200 Mo)…" });
  await run(pythonExe(), ["-m", "pip", "install", "--no-warn-script-location", "torch", "--index-url", TORCH_INDEX], pipLine("PyTorch"), { env });
  report({ step: 4, message: "Installation des autres modules…" });
  await run(pythonExe(), ["-m", "pip", "install", "--no-warn-script-location", "-r", requirementsFile], pipLine("Modules"), { env });

  for (const f of fs.readdirSync(home)) if (/^deps-.*\.ok$/.test(f)) fs.rmSync(path.join(home, f), { force: true });
  fs.writeFileSync(path.join(home, `deps-${requirementsHash(requirementsFile)}.ok`), new Date().toISOString());
  report({ step: 5, message: "Prêt !", progress: 1 });
  return pythonExe();
}

module.exports = { ensurePython, isReady, pythonExe, pythonHome };
