// Fetches the dashboard's data and keeps the newest copy of everything.

const SOURCES = {
  status: ["/api/status", 3000],
  metrics: ["/api/metrics", 3000],
  adaptive: ["/api/adaptive", 3000],
  arbiter: ["/api/arbiter", 3000],
  backup: ["/api/backup_path", 3000],
  incidents: ["/api/incidents", 3000],
  controller: ["/api/ctrl_metrics", 5000],
  events: ["/api/events", 10000],
  summary: ["/api/summary", 15000],
  flows: ["/api/flows/latest", 30000],
  anomalies: ["/api/anomalies", 30000],
  decisions: ["/api/decisions?limit=60", 5000],
  scheduler: ["/api/scheduler_stats", 5000],
  sensors: ["/api/sensors", 5000],
  topology: ["/api/topology", 60000],
};
const ALWAYS = ["status", "metrics", "adaptive", "arbiter", "topology", "controller"];
const HISTORY_LENGTH = 120;

export const data = { updated: null, error: null };
export const history = {
  total: [],
  rx: [],
  tx: [],
  cpu: [],
  memory: [],
  flowmods: [],
  nativeInterval: [],
  effectiveInterval: [],
};
const fetchedAt = {};

export async function getJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${url} returned ${response.status}`);
  return response.json();
}

function remember(series, value) {
  if (value == null) return;
  history[series].push(Number(value));
  if (history[series].length > HISTORY_LENGTH) history[series].shift();
}

function recordHistory(updated) {
  const { metrics, controller, adaptive, arbiter } = data;
  if (updated.includes("metrics") && metrics.fresh) {
    remember("total", metrics.totals.rx_rate_kbps + metrics.totals.tx_rate_kbps);
    remember("rx", metrics.totals.rx_rate_kbps);
    remember("tx", metrics.totals.tx_rate_kbps);
  }
  if (updated.includes("controller") && controller.available) {
    remember("cpu", controller.cpu_percent);
    remember("memory", controller.rss_mb);
    remember("flowmods", controller.flowmod_rate);
  }
  if (updated.includes("adaptive")) remember("nativeInterval", adaptive.polling_interval);
  if (updated.includes("arbiter")) remember("effectiveInterval", arbiter.effective_polling_s);
}

// Fetches what is due. `needed` are the sources only the open page uses.
export async function refresh(needed = [], force = false) {
  const now = Date.now();
  const due = [...new Set([...ALWAYS, ...needed])].filter(
    (name) => force || !fetchedAt[name] || now - fetchedAt[name] >= SOURCES[name][1] * 0.9,
  );
  const updated = [];
  let error = null;
  await Promise.all(
    due.map(async (name) => {
      try {
        data[name] = await getJson(SOURCES[name][0]);
        fetchedAt[name] = Date.now();
        updated.push(name);
      } catch (problem) {
        error = problem.message;
        if (name === "status") data.status = null;
      }
    }),
  );
  recordHistory(updated);
  data.error = error;
  if (updated.length) data.updated = Date.now();
}

// Lookups that several pages need

export const isActive = (id) =>
  Boolean(data.status?.connected_switch_ids.includes(Number(id.slice(1))));

export const portMetrics = (switchNumber, port) =>
  data.metrics?.ports.find((entry) => entry.switch === switchNumber && entry.port === port);

export const portsBySwitch = () => {
  const groups = {};
  for (const port of data.metrics?.ports || []) (groups[port.switch] ||= []).push(port);
  return groups;
};

export const switchLinks = () =>
  (data.topology?.links || []).filter((l) => l.source[0] === "s" && l.target[0] === "s");
