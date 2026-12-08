import express from "express";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import process from "node:process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { ProcessManager, ServiceConfig, ServiceName } from "./process/ProcessManager.js";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const defaultRoot = path.resolve(__dirname, "..");

/** Fonctions fournies par l'application de bureau (absentes en mode web). */
export interface DesktopHooks {
  version: string;
  checkUpdate: () => Promise<unknown>;
  installUpdate: () => Promise<unknown>;
  updateStatus: () => unknown;
}

export interface ServerOptions {
  port?: number;
  /** Dossier contenant public/ */
  root?: string;
  /** Dossier contenant server.py, train_v3.py, pokemon-showdown/ */
  runtimeRoot?: string;
  /** Donnees de l'utilisateur (cerveaux, stats, equipes). Par defaut : runtime/ */
  dataDir?: string;
  pythonCmd?: string;
  /** Executable Node pour Showdown (dans l'app : Electron lui-meme). */
  nodeCmd?: string;
  nodeEnv?: Record<string, string>;
  showdownSkipBuild?: boolean;
  autoStart?: boolean;
  backendPort?: number;
  desktop?: DesktopHooks;
}

function resolvePythonCommand(root: string, runtimeRoot: string): string {
  const fromEnv = process.env.PYTHON_CMD;
  if (fromEnv && fromEnv.trim().length > 0) {
    const configured = fromEnv.trim();
    return path.isAbsolute(configured) ? configured : path.resolve(root, configured);
  }
  const candidates = process.platform === "win32"
    ? [path.join(root, ".venv", "Scripts", "python.exe"), path.join(runtimeRoot, ".venv", "Scripts", "python.exe")]
    : [path.join(root, ".venv", "bin", "python"), path.join(runtimeRoot, ".venv", "bin", "python")];
  return candidates.find((candidate) => existsSync(candidate)) ?? "python";
}

export async function startServer(opts: ServerOptions = {}) {
  const root = opts.root ?? defaultRoot;
  const runtimeRoot = opts.runtimeRoot ?? path.join(root, "runtime");
  const dataDir = opts.dataDir ?? runtimeRoot;
  const port = opts.port ?? Number(process.env.PORT ?? 5177);
  const backendPort = opts.backendPort ?? Number(process.env.IAASUKA_BACKEND_PORT ?? 50562);
  const legacyBase = process.env.LEGACY_BASE_URL || `http://127.0.0.1:${backendPort}`;
  mkdirSync(dataDir, { recursive: true });

  const sharedEnv: Record<string, string> = {
    IAASUKA_DATA_DIR: dataDir,
    IAASUKA_BACKEND_PORT: String(backendPort),
    IAASUKA_PARENT_PID: String(process.pid),
    // Node pour le calculateur de degats (dans l'app : Electron joue le role de Node).
    IAASUKA_NODE_CMD: opts.nodeCmd ?? "node",
    ...(opts.nodeEnv?.ELECTRON_RUN_AS_NODE ? { IAASUKA_NODE_ELECTRON: "1" } : {}),
  };
  const services: ServiceConfig[] = [
    {
      name: "showdown",
      command: opts.nodeCmd ?? "node",
      args: ["pokemon-showdown", "start", "--no-security", ...(opts.showdownSkipBuild ? ["--skip-build"] : [])],
      cwd: path.join(runtimeRoot, "pokemon-showdown"),
      env: { ...(opts.nodeEnv ?? {}) },
    },
    {
      name: "legacyBackend",
      command: opts.pythonCmd ?? resolvePythonCommand(root, runtimeRoot),
      args: ["server.py"],
      cwd: runtimeRoot,
      env: sharedEnv,
    },
  ];

  const manager = new ProcessManager(services, path.join(dataDir, "child-pids.json"));
  manager.cleanupStale();

  const app = express();
  app.use(express.json({ limit: "1mb" }));
  app.use(express.static(path.join(root, "public")));

  async function proxyLegacy(pathname: string, init?: RequestInit) {
    const response = await fetch(`${legacyBase}${pathname}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    });
    const text = await response.text();
    let payload: unknown = text;
    try {
      payload = text ? JSON.parse(text) : {};
    } catch {
      // texte brut
    }
    return { ok: response.ok, status: response.status, payload };
  }

  app.get("/api/health", (_req, res) => {
    res.json({ ok: true, app: "iaasuka-next", version: opts.desktop?.version ?? null, now: new Date().toISOString() });
  });

  app.get("/api/next/state", (_req, res) => {
    res.json({ services: manager.getState() });
  });

  app.get("/api/next/logs/:service", (req, res) => {
    const service = req.params.service as ServiceName;
    const limit = Number(req.query.limit ?? 250);
    if (!["showdown", "legacyBackend"].includes(service)) {
      return res.status(400).json({ error: "unknown service" });
    }
    return res.json({ lines: manager.getLogs(service, limit) });
  });

  app.post("/api/next/services/start", async (req, res) => {
    const body = (req.body ?? {}) as { services?: ServiceName[] };
    const target: ServiceName[] = body.services?.length ? body.services : ["showdown", "legacyBackend"];
    for (const s of target) await manager.start(s);
    return res.json({ ok: true, services: manager.getState() });
  });

  app.post("/api/next/services/stop", async (req, res) => {
    const body = (req.body ?? {}) as { services?: ServiceName[] };
    const target: ServiceName[] = body.services?.length ? body.services : ["legacyBackend", "showdown"];
    for (const s of target) await manager.stop(s);
    return res.json({ ok: true, services: manager.getState() });
  });

  // ── Mises a jour (application de bureau uniquement) ──
  app.get("/api/next/app", (_req, res) => {
    const d = opts.desktop;
    res.json({ desktop: !!d, version: d?.version ?? packageVersion(root), update: d ? d.updateStatus() : null });
  });
  app.post("/api/next/app/check-update", async (_req, res) => {
    if (!opts.desktop) return res.json({ desktop: false });
    try {
      return res.json(await opts.desktop.checkUpdate());
    } catch (err) {
      return res.status(500).json({ error: (err as Error).message });
    }
  });
  app.post("/api/next/app/install-update", async (_req, res) => {
    if (!opts.desktop) return res.status(400).json({ error: "Disponible seulement dans l'application" });
    try {
      return res.json(await opts.desktop.installUpdate());
    } catch (err) {
      return res.status(500).json({ error: (err as Error).message });
    }
  });

  app.all("/api/*", async (req, res) => {
    if (req.path.startsWith("/api/next/")) {
      return res.status(404).json({ error: "unknown next endpoint" });
    }
    try {
      const method = req.method.toUpperCase();
      const hasBody = !["GET", "HEAD"].includes(method);
      const result = await proxyLegacy(req.originalUrl, {
        method,
        body: hasBody ? JSON.stringify(req.body ?? {}) : undefined,
      });
      return res.status(result.status).json(result.payload);
    } catch (err) {
      return res.status(503).json({ error: `moteur IA indisponible : ${(err as Error).message}` });
    }
  });

  app.get("*", (_req, res) => {
    res.sendFile(path.join(root, "public", "index.html"));
  });

  const server = await new Promise<import("node:http").Server>((resolve, reject) => {
    const s = app.listen(port, "127.0.0.1", () => resolve(s));
    s.once("error", reject);
  });
  console.log(`IAASUKA Next running on http://127.0.0.1:${port}`);

  const autoStart = opts.autoStart ?? process.env.AUTO_START_SERVICES === "1";
  if (autoStart) {
    await manager.start("showdown");
    await manager.start("legacyBackend");
    console.log("Services auto-started.");
  }

  const stop = async () => {
    await manager.stopAll();
    await new Promise<void>((resolve) => server.close(() => resolve()));
  };
  return { port, url: `http://127.0.0.1:${port}`, manager, stop };
}

// Lancement direct : `tsx src/server.ts` ou `node dist/server.js`
const isMain = process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;
if (isMain) {
  const handle = await startServer();
  const shutdown = async () => {
    await handle.stop();
    process.exit(0);
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
  if (process.platform === "win32") process.on("SIGHUP", shutdown); // fenetre de console fermee
}

/** Version de package.json (affichée aussi hors de l'application de bureau). */
function packageVersion(root: string): string | null {
  try {
    return JSON.parse(readFileSync(path.join(root, "package.json"), "utf8")).version ?? null;
  } catch {
    return null;
  }
}
