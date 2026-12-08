import express from "express";
import { existsSync } from "node:fs";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import { ProcessManager, ServiceConfig, ServiceName } from "./process/ProcessManager.js";
import { StateStore } from "./services/StateStore.js";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const root = path.resolve(__dirname, "..");
const runtimeRoot = path.join(root, "runtime");

const app = express();
const port = Number(process.env.PORT ?? 5177);
const legacyBase = process.env.LEGACY_BASE_URL || "http://127.0.0.1:50562";

function resolvePythonCommand(): string {
  const fromEnv = process.env.PYTHON_CMD;
  if (fromEnv && fromEnv.trim().length > 0) {
    const configured = fromEnv.trim();
    return path.isAbsolute(configured) ? configured : path.resolve(root, configured);
  }

  const candidates = process.platform === "win32"
    ? [
        path.join(root, ".venv", "Scripts", "python.exe"),
        path.join(runtimeRoot, ".venv", "Scripts", "python.exe"),
      ]
    : [
        path.join(root, ".venv", "bin", "python"),
        path.join(runtimeRoot, ".venv", "bin", "python"),
      ];

  const found = candidates.find((candidate) => existsSync(candidate));
  return found ?? "python";
}

app.use(express.json({ limit: "1mb" }));
app.use(express.static(path.join(root, "public")));

const services: ServiceConfig[] = [
  {
    name: "showdown",
    command: "node",
    args: ["pokemon-showdown", "start", "--no-security"],
    cwd: path.join(runtimeRoot, "pokemon-showdown"),
  },
  {
    name: "legacyBackend",
    command: resolvePythonCommand(),
    args: ["server.py"],
    cwd: runtimeRoot,
  },
];

const manager = new ProcessManager(services);
const stateStore = new StateStore(path.join(root, "data", "app-state.json"));

stateStore.ensureFile();

async function proxyLegacy(pathname: string, init?: RequestInit) {
  const response = await fetch(`${legacyBase}${pathname}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
  });

  const text = await response.text();
  let payload: unknown = text;
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    // keep raw text
  }

  return {
    ok: response.ok,
    status: response.status,
    payload,
  };
}

app.get("/api/health", (_req, res) => {
  res.json({ ok: true, app: "iaasuka-next", now: new Date().toISOString() });
});

app.get("/api/next/state", (_req, res) => {
  res.json({
    services: manager.getState(),
  });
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
  for (const s of target) {
    await manager.start(s);
  }
  return res.json({ ok: true, services: manager.getState() });
});

app.post("/api/next/services/stop", async (req, res) => {
  const body = (req.body ?? {}) as { services?: ServiceName[] };
  const target: ServiceName[] = body.services?.length ? body.services : ["legacyBackend", "showdown"];
  for (const s of target) {
    await manager.stop(s);
  }
  return res.json({ ok: true, services: manager.getState() });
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
    return res.status(503).json({ error: `legacy backend unavailable: ${(err as Error).message}` });
  }
});

app.get("*", (_req, res) => {
  res.sendFile(path.join(root, "public", "index.html"));
});

const server = app.listen(port, "127.0.0.1", async () => {
  console.log(`IAASUKA Next running on http://127.0.0.1:${port}`);
  if (process.env.AUTO_START_SERVICES === "1") {
    await manager.start("showdown");
    await manager.start("legacyBackend");
    console.log("Services auto-started.");
  }
});

const shutdown = async () => {
  await manager.stopAll();
  server.close(() => process.exit(0));
};

process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);
if (process.platform === "win32") process.on("SIGHUP", shutdown); // fenetre de console fermee
