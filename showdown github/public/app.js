const qs = (s) => document.querySelector(s);

async function call(url, method = "GET", body) {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    payload = null;
  }
  if (!res.ok) {
    throw new Error((payload && payload.error) || `HTTP ${res.status}`);
  }
  return payload;
}

function setText(sel, value) {
  const el = qs(sel);
  if (el) el.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

async function refresh() {
  try {
    const [state, showdownLogs, backendLogs, stats, status] = await Promise.all([
      call("/api/state"),
      call("/api/logs/showdown?limit=140"),
      call("/api/logs/legacyBackend?limit=140"),
      call("/api/bot/stats"),
      call("/api/bot/status"),
    ]);
    setText("#service-state", state.services);
    setText("#logs-showdown", (showdownLogs.lines || []).join("\n"));
    setText("#logs-backend", (backendLogs.lines || []).join("\n"));
    setText("#online-stats", stats);
    setText("#online-status", status);
  } catch (err) {
    setText("#online-status", `Erreur refresh: ${err.message}`);
  }
}

qs("#btn-start-all")?.addEventListener("click", async () => {
  await call("/api/services/start", "POST", {});
  await refresh();
});

qs("#btn-stop-all")?.addEventListener("click", async () => {
  await call("/api/services/stop", "POST", {});
  await refresh();
});

qs("#btn-refresh")?.addEventListener("click", refresh);

qs("#btn-stop-online")?.addEventListener("click", async () => {
  await call("/api/bot/stop-online", "POST", {});
  await refresh();
});

qs("#online-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  data.n_battles = Number(data.n_battles || 10);
  const payload = {
    checkpoint: data.checkpoint || "auto",
    n_battles: data.n_battles,
    username: data.username || "IAASUKA",
    password: data.password || "",
    mode: data.mode || "ladder",
    opponent: data.opponent || "",
    learn_online: true,
    format: data.format || "gen9ou",
    team: "",
    intro_message: "",
  };
  try {
    await call("/api/bot/start-online", "POST", payload);
    await refresh();
  } catch (err) {
    setText("#online-status", `Erreur start-online: ${err.message}`);
  }
});

setInterval(refresh, 2000);
refresh();
