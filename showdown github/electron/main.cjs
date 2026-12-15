const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { app, BrowserWindow, shell, nativeImage, dialog, Menu } = require("electron");
const { ensurePython } = require("./python-setup.cjs");
const { createUpdater } = require("./updater.cjs");

const ROOT = path.join(__dirname, "..");
const RUNTIME = path.join(ROOT, "runtime");
const ICON = path.join(ROOT, "assets", "maraiste.png");
const PORTS = [5177, 5178, 5179, 5180, 5181];

if (!app.requestSingleInstanceLock()) {
  app.quit();
  process.exit(0);
}

let mainWindow = null;
let setupWindow = null;
let serverHandle = null;
let quitting = false;

const updater = createUpdater({
  app,
  currentVersion: app.getVersion(),
  onQuit: async () => {
    quitting = true;
    await stopServer();
    app.quit();
  },
});

function loadIcon() {
  const icon = nativeImage.createFromPath(ICON);
  return icon.isEmpty() ? undefined : icon;
}

// ── Ecran de demarrage / installation ──
function showSetup() {
  setupWindow = new BrowserWindow({
    width: 560, height: 330, resizable: false, frame: false, show: false,
    backgroundColor: "#0b0f14", icon: loadIcon(),
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  setupWindow.loadFile(path.join(__dirname, "setup.html"));
  setupWindow.once("ready-to-show", () => setupWindow?.show());
}

function setupReport(info) {
  if (!setupWindow || setupWindow.isDestroyed()) return;
  const js = `window.report && window.report(${JSON.stringify(info)})`;
  setupWindow.webContents.executeJavaScript(js).catch(() => {});
}

// ── Donnees utilisateur ──
function dataDir() {
  // En developpement : les fichiers du depot (comme avant). Installe : AppData.
  return app.isPackaged ? path.join(app.getPath("userData"), "data") : RUNTIME;
}

function seedData(dir) {
  // Au premier lancement, copie les cerveaux livres avec l'application.
  const models = path.join(dir, "models");
  fs.mkdirSync(models, { recursive: true });
  const seed = path.join(ROOT, "seed-models");
  if (!fs.existsSync(seed)) return;
  for (const f of fs.readdirSync(seed)) {
    const dest = path.join(models, f);
    if (!fs.existsSync(dest)) fs.copyFileSync(path.join(seed, f), dest);
  }
  // Mise a jour : le cerveau livre remplace le "best" local s'il est meilleur a l'evaluation.
  const best = "iaasuka_v3_best.pt";
  const wr = (file) => {
    try { return Number(JSON.parse(fs.readFileSync(file, "utf8")).best_wr) || 0; } catch { return 0; }
  };
  const seedBest = path.join(seed, best);
  const localBest = path.join(models, best);
  if (fs.existsSync(seedBest) && wr(seedBest + ".json") > wr(localBest + ".json")) {
    fs.copyFileSync(seedBest, localBest);
    fs.copyFileSync(seedBest + ".json", localBest + ".json");
  }
}

async function resolvePython() {
  if (!app.isPackaged) {
    const venv = path.join(ROOT, ".venv", "Scripts", "python.exe");
    return fs.existsSync(venv) ? venv : "python";
  }
  return ensurePython(path.join(RUNTIME, "requirements.txt"), setupReport);
}

async function startServer(pythonCmd) {
  const { startServer: start } = await import(pathToFileURL(path.join(ROOT, "dist", "server.js")).href);
  const dir = dataDir();
  seedData(dir);
  let lastErr;
  for (const port of PORTS) {
    try {
      return await start({
        port,
        root: ROOT,
        runtimeRoot: RUNTIME,
        dataDir: dir,
        pythonCmd,
        nodeCmd: process.execPath,
        nodeEnv: { ELECTRON_RUN_AS_NODE: "1" },
        showdownSkipBuild: app.isPackaged,
        autoStart: true,
        desktop: {
          version: app.getVersion(),
          checkUpdate: () => updater.check(),
          installUpdate: () => updater.install(),
          updateStatus: () => updater.status(),
        },
      });
    } catch (err) {
      lastErr = err;
      if (err && err.code !== "EADDRINUSE") throw err;
    }
  }
  throw lastErr;
}

async function stopServer() {
  const h = serverHandle;
  serverHandle = null;
  if (h) {
    try {
      await h.stop();
    } catch {
      // deja arrete
    }
  }
}

function createMainWindow(url) {
  mainWindow = new BrowserWindow({
    width: 1420, height: 900, minWidth: 1080, minHeight: 700,
    title: `IAASUKA Next ${app.getVersion()}`,
    backgroundColor: "#0b0f14", autoHideMenuBar: true, icon: loadIcon(), show: false,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  mainWindow.loadURL(url);
  mainWindow.once("ready-to-show", () => {
    mainWindow?.show();
    if (setupWindow && !setupWindow.isDestroyed()) setupWindow.close();
    setupWindow = null;
  });
  mainWindow.webContents.setWindowOpenHandler(({ url: target }) => {
    shell.openExternal(target);
    return { action: "deny" };
  });
}

app.on("second-instance", () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.whenReady().then(async () => {
  Menu.setApplicationMenu(null);
  showSetup();
  try {
    setupReport({ step: 0, message: "Préparation…" });
    const python = await resolvePython();
    setupReport({ step: 5, message: "Démarrage du serveur Showdown et du moteur IA…" });
    serverHandle = await startServer(python);
    createMainWindow(serverHandle.url);
    // Verification des mises a jour : au demarrage puis toutes les 6 h.
    setTimeout(() => updater.check(), 8000);
    setInterval(() => updater.check(), 6 * 3600 * 1000);
  } catch (err) {
    console.error(err);
    await dialog.showMessageBox({
      type: "error",
      title: "IAASUKA Next",
      message: "Le démarrage a échoué",
      detail: `${err?.message || err}\n\nVérifie ta connexion internet (nécessaire au premier lancement) puis relance l'application.`,
    });
    quitting = true;
    await stopServer();
    app.quit();
  }
});

app.on("before-quit", (event) => {
  if (quitting || !serverHandle) return;
  event.preventDefault();
  quitting = true;
  stopServer().finally(() => app.quit());
});

app.on("window-all-closed", () => {
  app.quit();
});
