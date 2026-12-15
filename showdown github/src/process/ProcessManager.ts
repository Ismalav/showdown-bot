import { spawn, spawnSync, ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";

/** Termine un processus et tous ses enfants. */
export function killTree(pid: number) {
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/PID", String(pid), "/T", "/F"], { windowsHide: true });
  } else {
    try {
      process.kill(pid, "SIGTERM");
    } catch {
      // deja termine
    }
  }
}

function isAlive(pid: number) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

export type ServiceName = "showdown" | "legacyBackend";

export interface ServiceConfig {
  name: ServiceName;
  command: string;
  args: string[];
  cwd: string;
  env?: Record<string, string>;
}

interface ManagedService {
  config: ServiceConfig;
  process: ChildProcessWithoutNullStreams | null;
  logs: string[];
  status: "stopped" | "starting" | "running" | "error";
  lastError?: string;
  startedAt?: string;
}

const MAX_LOG_LINES = 1200;

export class ProcessManager {
  private services: Map<ServiceName, ManagedService> = new Map();

  /** pidFile : memorise les processus lances, pour les nettoyer si l'app a ete tuee brutalement. */
  constructor(configs: ServiceConfig[], private pidFile?: string) {
    for (const config of configs) {
      this.services.set(config.name, {
        config,
        process: null,
        logs: [],
        status: "stopped",
      });
    }
  }

  /** Arrete les services restes orphelins apres un arret brutal de l'application. */
  cleanupStale() {
    if (!this.pidFile || !existsSync(this.pidFile)) return;
    try {
      const pids = JSON.parse(readFileSync(this.pidFile, "utf8")) as number[];
      for (const pid of pids) {
        if (pid && pid !== process.pid && isAlive(pid)) killTree(pid);
      }
    } catch {
      // fichier illisible : on ignore
    }
    this.savePids();
  }

  private savePids() {
    if (!this.pidFile) return;
    const pids = [...this.services.values()].map((s) => s.process?.pid).filter((p): p is number => !!p);
    try {
      writeFileSync(this.pidFile, JSON.stringify(pids));
    } catch {
      // dossier en lecture seule : sans importance
    }
  }

  getState() {
    const entries = [...this.services.values()].map((s) => ({
      name: s.config.name,
      status: s.status,
      pid: s.process?.pid ?? null,
      startedAt: s.startedAt ?? null,
      lastError: s.lastError ?? null,
      logSize: s.logs.length,
    }));
    return entries;
  }

  getLogs(serviceName: ServiceName, limit = 250) {
    const service = this.services.get(serviceName);
    if (!service) return [];
    return service.logs.slice(-Math.max(1, limit));
  }

  isRunning(serviceName: ServiceName): boolean {
    const service = this.services.get(serviceName);
    return !!service && service.status === "running" && !!service.process;
  }

  async start(serviceName: ServiceName): Promise<void> {
    const service = this.services.get(serviceName);
    if (!service) throw new Error(`Unknown service: ${serviceName}`);
    if (service.process && service.status === "running") return;

    service.status = "starting";
    service.lastError = undefined;

    const child = spawn(service.config.command, service.config.args, {
      cwd: service.config.cwd,
      env: {
        ...process.env,
        PYTHONIOENCODING: "utf-8",
        PYTHONUNBUFFERED: "1",
        ...service.config.env,
      },
      stdio: "pipe",
      windowsHide: true,
    });

    service.process = child;
    service.startedAt = new Date().toISOString();

    const pushLog = (line: string) => {
      service.logs.push(`[${new Date().toISOString()}] ${line}`);
      if (service.logs.length > MAX_LOG_LINES) {
        service.logs.splice(0, service.logs.length - MAX_LOG_LINES);
      }
    };

    // Un morceau recu ne s'arrete pas forcement en fin de ligne :
    // on garde la fin incomplete pour le morceau suivant.
    const lineReader = (prefix: string) => {
      let pending = "";
      return {
        push(buffer: Buffer) {
          pending += buffer.toString("utf8");
          const parts = pending.split(/\r?\n/);
          pending = parts.pop() ?? "";
          for (const line of parts) if (line) pushLog(prefix + line);
        },
        flush() {
          if (pending) pushLog(prefix + pending);
          pending = "";
        },
      };
    };
    const out = lineReader("");
    const err = lineReader("[stderr] ");
    child.stdout.on("data", (buffer: Buffer) => out.push(buffer));
    child.stderr.on("data", (buffer: Buffer) => err.push(buffer));

    child.on("spawn", () => {
      service.status = "running";
      this.savePids();
      pushLog(`Service ${service.config.name} started (pid=${child.pid})`);
    });

    child.on("error", (err) => {
      service.status = "error";
      service.lastError = err.message;
      pushLog(`Service ${service.config.name} error: ${err.message}`);
    });

    child.on("exit", (code, signal) => {
      out.flush();
      err.flush();
      pushLog(`Service ${service.config.name} exited (code=${code}, signal=${signal})`);
      service.process = null;
      this.savePids();
      if (service.status !== "stopped") {
        service.status = code === 0 ? "stopped" : "error";
      }
    });
  }

  async stop(serviceName: ServiceName): Promise<void> {
    const service = this.services.get(serviceName);
    if (!service || !service.process) {
      if (service) service.status = "stopped";
      return;
    }

    service.status = "stopped";
    const proc = service.process;

    await new Promise<void>((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        resolve();
      };

      proc.once("exit", () => finish());
      if (proc.exitCode !== null) return finish();

      if (process.platform === "win32" && proc.pid) {
        // Sous Windows, kill() ne tue pas les enfants (entrainement, session online...).
        killTree(proc.pid);
      } else {
        proc.kill("SIGTERM");
      }

      setTimeout(() => {
        if (proc.exitCode === null) {
          proc.kill("SIGKILL");
        }
        finish();
      }, 3000);
    });
  }

  async stopAll(): Promise<void> {
    await this.stop("legacyBackend");
    await this.stop("showdown");
  }
}
