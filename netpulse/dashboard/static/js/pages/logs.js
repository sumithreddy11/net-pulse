import { getJson } from "../data.js";
import { byId, dateTime, esc, fillTable, num, setOptions, tag } from "../ui.js";

const TONES = { CRITICAL: "bad", ERROR: "bad", WARNING: "warn" };
const REFRESH_MS = 5000;
const FILTERS = {
  q: "log-search",
  entity: "log-entity",
  severity: "log-severity",
  component: "log-component",
  mode: "log-age",
  size: "log-size",
};
let page = 1;
let request = 0;
let loadedAt = 0;

const query = () => {
  const values = Object.entries(FILTERS).map(([name, id]) => [name, byId(id).value]);
  return new URLSearchParams([...values, ["page", page]]);
};

function show(logs) {
  setOptions("log-component", "All programs", logs.components.map((c) => [c, c]));
  fillTable(
    "log-table",
    [
      ["Time", (e) => (e.ts ? dateTime(e.ts) : '<span class="muted">undated</span>')],
      ["Severity", (e) => tag(e.severity, TONES[e.severity])],
      ["Program", (e) => esc(e.component)],
      ["Event", (e) => esc(e.event)],
      ["Sensor / switch", (e) => esc(e.entity || "")],
      ["Message", (e) => `<span class="message" title="${esc(e.message)}">${esc(e.message)}</span>`],
    ],
    logs.items,
  );
  const missing = logs.sources.filter((source) => !source.available).map((source) => source.key);
  byId("log-summary").textContent =
    `${num(logs.total)} entries; the newest ${num(logs.max_entries_per_source)} of each source are searched` +
    (missing.length ? `. Not available: ${missing.join(", ")}` : "");
  page = logs.page;
  byId("log-page").textContent = `Page ${logs.page} of ${logs.pages}`;
  byId("log-previous").disabled = logs.page <= 1;
  byId("log-next").disabled = logs.page >= logs.pages;
}

async function load() {
  const number = ++request;
  loadedAt = Date.now();
  try {
    const logs = await getJson(`/api/logs?${query()}`);
    if (number === request) show(logs); // a newer request may have been sent meanwhile
  } catch (error) {
    if (number === request) byId("log-summary").textContent = `Logs unavailable: ${error.message}`;
  }
}

export default {
  id: "logs",
  needs: [],
  setup() {
    let timer = null;
    const restart = () => {
      page = 1;
      load();
    };
    for (const id of Object.values(FILTERS)) {
      const field = byId(id);
      if (field.tagName === "SELECT") field.onchange = restart;
      else
        field.oninput = () => {
          clearTimeout(timer);
          timer = setTimeout(restart, 300);
        };
    }
    byId("log-previous").onclick = () => {
      page -= 1;
      load();
    };
    byId("log-next").onclick = () => {
      page += 1;
      load();
    };
    byId("log-download").onclick = () => {
      window.location = `/api/logs/export?${query()}`;
    };
  },
  draw() {
    if (!loadedAt || (byId("log-auto").checked && Date.now() - loadedAt >= REFRESH_MS)) load();
  },
};
