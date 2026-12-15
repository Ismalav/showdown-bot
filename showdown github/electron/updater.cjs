// Mises a jour depuis les releases GitHub du depot.
// La release contient IAASUKA-<version>-win.zip (copie complete de l'application).
// Installation : telechargement + extraction, puis updater.ps1 attend la fermeture
// de l'app, copie les fichiers par-dessus et la relance. Les donnees de l'utilisateur
// (AppData) et Python (LOCALAPPDATA) ne sont pas touches.
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn, spawnSync } = require("node:child_process");

const REPO = process.env.IAASUKA_UPDATE_REPO || "Ismalav/showdown-bot";
const API = `https://api.github.com/repos/${REPO}/releases/latest`;

function compareVersions(a, b) {
  const pa = String(a).replace(/^v/, "").split(".").map(Number);
  const pb = String(b).replace(/^v/, "").split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const d = (pa[i] || 0) - (pb[i] || 0);
    if (d) return d > 0 ? 1 : -1;
  }
  return 0;
}

function createUpdater({ app, currentVersion, onQuit }) {
  const state = { status: "idle", latest: null, notes: null, progress: null, error: null, checkedAt: null, asset: null };

  async function check() {
    state.status = "checking";
    state.error = null;
    try {
      const res = await fetch(API, { headers: { "User-Agent": "IAASUKA-Next", Accept: "application/vnd.github+json" } });
      if (res.status === 404) {
        Object.assign(state, { status: "idle", latest: null, checkedAt: Date.now() });
        return snapshot();
      }
      if (!res.ok) throw new Error(`GitHub a répondu ${res.status}`);
      const rel = await res.json();
      const version = String(rel.tag_name || "").replace(/^v/, "");
      const asset = (rel.assets || []).find((a) => /-win\.zip$/i.test(a.name));
      const newer = version && asset && compareVersions(version, currentVersion) > 0;
      Object.assign(state, {
        status: "idle",
        latest: newer ? version : null,
        notes: newer ? String(rel.body || "").slice(0, 2000) : null,
        asset: newer ? { url: asset.browser_download_url, size: asset.size, name: asset.name } : null,
        checkedAt: Date.now(),
      });
    } catch (err) {
      Object.assign(state, { status: "error", error: err.message, checkedAt: Date.now() });
    }
    return snapshot();
  }

  function snapshot() {
    const { asset, ...rest } = state;
    return { ...rest, current: currentVersion, available: !!state.latest, size: asset?.size ?? null };
  }

  async function install() {
    if (!app.isPackaged) throw new Error("Mise à jour possible seulement depuis l'application installée");
    if (!state.asset) await check();
    if (!state.asset) throw new Error("Aucune mise à jour disponible");
    if (state.status === "downloading" || state.status === "installing") return snapshot();

    const work = path.join(os.tmpdir(), "iaasuka-update");
    fs.rmSync(work, { recursive: true, force: true });
    fs.mkdirSync(work, { recursive: true });
    const zip = path.join(work, state.asset.name);
    const extracted = path.join(work, "app");

    state.status = "downloading";
    state.progress = 0;
    (async () => {
      try {
        const res = await fetch(state.asset.url, { headers: { "User-Agent": "IAASUKA-Next" } });
        if (!res.ok || !res.body) throw new Error(`Téléchargement impossible (${res.status})`);
        const total = Number(res.headers.get("content-length") || state.asset.size || 0);
        let got = 0;
        const out = fs.createWriteStream(zip);
        for await (const chunk of res.body) {
          got += chunk.length;
          if (!out.write(chunk)) await new Promise((r) => out.once("drain", r));
          if (total) state.progress = got / total;
        }
        await new Promise((r, j) => out.end((e) => (e ? j(e) : r())));

        state.status = "installing";
        fs.mkdirSync(extracted, { recursive: true });
        const tar = spawnSync("tar", ["-xf", zip, "-C", extracted], { windowsHide: true });
        if (tar.status !== 0) throw new Error("Archive de mise à jour illisible");
        // L'archive peut contenir un dossier racine unique.
        const entries = fs.readdirSync(extracted);
        const source = entries.length === 1 && fs.statSync(path.join(extracted, entries[0])).isDirectory()
          ? path.join(extracted, entries[0]) : extracted;
        if (!fs.existsSync(path.join(source, path.basename(process.execPath)))) {
          throw new Error("Archive de mise à jour incomplète");
        }

        const script = path.join(work, "updater.ps1");
        fs.copyFileSync(path.join(__dirname, "updater.ps1"), script);
        fs.writeFileSync(path.join(work, "updater.json"), JSON.stringify({
          pid: process.pid,
          source,
          dest: path.dirname(process.execPath),
          exe: path.basename(process.execPath),
          version: state.latest,
        }), "utf8");
        spawn("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script], {
          detached: true, stdio: "ignore", windowsHide: true,
        }).unref();
        await onQuit();
      } catch (err) {
        Object.assign(state, { status: "error", error: err.message });
      }
    })();
    return snapshot();
  }

  return { check, install, status: snapshot };
}

module.exports = { createUpdater, compareVersions };
