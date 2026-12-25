import { data } from "../data.js";
import { byId, card, clock, duration, esc, fillTable, fixed, setOptions, tag } from "../ui.js";

const CATEGORIES = {
  measurement: "Measurement",
  communication: "Offline sensor",
  traffic_anomaly: "Traffic anomaly",
  zone_risk: "Hazard zone",
  link_failure: "Link failure",
  backup_path: "Backup path",
  head: "HEAD",
  link: "Link load",
  polling: "Polling",
};
const SEVERITIES = ["CRITICAL", "HIGH", "WARNING"];
const TREND_TONES = { PERSISTENT: "warn", INTERMITTENT: "warn", ESCALATING: "bad", RECOVERING: "ok" };

const category = (entry) => esc(CATEGORIES[entry.category] || entry.category);
const severity = (entry) => tag(entry.severity, entry.severity);

function observed({ value, unit }) {
  if (value == null) return "—";
  return typeof value === "number" ? `${value.toFixed(2)} ${esc(unit || "")}` : esc(value);
}

function trend({ investigation, escalation_prediction: prediction }) {
  if (!investigation) return "—";
  const name = investigation.classification;
  const risk = prediction?.escalation_probability;
  return (
    tag(name, TREND_TONES[name]) +
    (risk == null ? "" : ` <span class="muted">${fixed(risk * 100, 0, " %")} may escalate</span>`)
  );
}

function advice({ diagnosis }) {
  if (!diagnosis) return "—";
  return `<span title="${esc(diagnosis.recommended_action)}">${esc(diagnosis.matched_issue || diagnosis.recommended_action)}</span>`;
}

function drawBanner(incidents) {
  const counts = SEVERITIES.map((level) => incidents.active.filter((e) => e.severity === level).length);
  const worst = SEVERITIES[counts.findIndex((count) => count > 0)] || "CLEAR";
  const banner = byId("incident-banner");
  banner.className = `banner ${worst}`;
  banner.innerHTML = `<b>${worst}</b> <span>${
    worst === "CLEAR"
      ? "No active incidents"
      : SEVERITIES.map((level, i) => `${counts[i]} ${level.toLowerCase()}`).join(", ")
  }</span><span class="muted">HEAD ${incidents.head_fresh ? "is reporting" : "is not reporting"}, updated ${clock(incidents.updated_at)}</span>`;
}

function draw() {
  const { incidents } = data;
  if (!incidents) return;
  drawBanner(incidents);
  const c = incidents.counters;
  byId("incident-cards").innerHTML = [
    card("Critical readings", c.critical_measurements, "", c.critical_measurements ? "bad" : ""),
    card("Warning readings", c.warning_measurements, "", c.warning_measurements ? "warn" : ""),
    card("Invalid readings", c.invalid_measurements, "", c.invalid_measurements ? "warn" : ""),
    card("Traffic anomalies", c.active_traffic_anomalies, "", c.active_traffic_anomalies ? "warn" : ""),
    card("Offline sensors", c.offline_sensors, "", c.offline_sensors ? "bad" : ""),
    card("Link failures", c.link_failures, "", c.link_failures ? "bad" : ""),
    card("Backup path", c.backup_path_active ? "in use" : "standby", "", c.backup_path_active ? "warn" : ""),
  ].join("");

  const wanted = byId("incident-category").value;
  const text = byId("incident-search").value.trim().toLowerCase();
  fillTable(
    "incident-table",
    [
      ["Since", (e) => `${clock(e.detected_at)} <span class="muted">${duration(Date.now() / 1000 - e.detected_at)}</span>`],
      ["Name", (e) => esc(e.ident)],
      ["Category", category],
      ["Severity", severity],
      ["State", (e) => esc(e.state)],
      ["Observed", observed],
      ["Trend", trend],
      ["Advice", advice],
    ],
    incidents.active.filter(
      (e) => (!wanted || e.category === wanted) && e.ident.toLowerCase().includes(text),
    ),
  );

  const kind = byId("history-category").value;
  const level = byId("history-severity").value;
  fillTable(
    "history-table",
    [
      ["Time", (e) => clock(e.ts)],
      ["Category", category],
      ["Severity", severity],
      ["Change", (e) => esc(e.detail)],
    ],
    incidents.history.filter((e) => (!kind || e.category === kind) && (!level || e.severity === level)),
  );
}

export default {
  id: "incidents",
  needs: ["incidents"],
  draw,
  setup() {
    const options = Object.entries(CATEGORIES);
    setOptions("incident-category", "All categories", options);
    setOptions("history-category", "All categories", options);
    setOptions("history-severity", "All severities", [...SEVERITIES, "INFO"].map((s) => [s, s]));
    for (const id of ["incident-category", "history-category", "history-severity"]) byId(id).onchange = draw;
    byId("incident-search").oninput = draw;
  },
};
