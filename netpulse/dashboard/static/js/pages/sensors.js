import { COLORS } from "../chart.js";
import { data, getJson } from "../data.js";
import { byId, clock, dateTime, duration, esc, fixed, row, setOptions, tag } from "../ui.js";

const LABELS = { ok: "Normal", warn: "Warning", bad: "Critical", off: "Offline" };
const STATE_COLORS = { normal: COLORS.green, warning: "#f5a623", critical: "#ff5c5c" };
const HISTORY_POINTS = 300;
let selected = null;
let measured = null; // stored readings of the selected sensor

function severity({ communication_state: contact, decision, measurement_fault: fault, investigation }) {
  if (contact !== "ONLINE") return "off";
  if (["CRITICAL", "INVALID_DATA"].includes(decision) || decision?.startsWith("SENSOR_FAULT_")) return "bad";
  const trend = investigation?.classification || "NORMAL";
  return fault || !["NORMAL", "RECOVERING"].includes(trend) ? "warn" : "ok";
}

const risk = (sensor) => sensor.investigation?.risk_score ?? -1;
const milliseconds = (seconds) => fixed(seconds == null ? null : seconds * 1000, 0, " ms");

function matching(sensors) {
  const text = byId("sensor-search").value.trim().toLowerCase();
  const wanted = { state: byId("sensor-state").value, type: byId("sensor-type").value, zone: byId("sensor-zone").value };
  const found = sensors.filter(
    (s) =>
      `${s.sensor_id} ${s.sensor_type} ${s.description} ${s.host}`.toLowerCase().includes(text) &&
      (!wanted.state || severity(s) === wanted.state) &&
      (!wanted.type || s.sensor_type === wanted.type) &&
      (!wanted.zone || s.zones.includes(wanted.zone)),
  );
  return found.sort((a, b) => risk(b) - risk(a) || a.sensor_id.localeCompare(b.sensor_id));
}

function drawList(sensors) {
  const unique = (values) => [...new Set(values)].sort().map((value) => [value, value.replace(/_/g, " ")]);
  setOptions("sensor-type", "All types", unique(sensors.map((s) => s.sensor_type)));
  setOptions("sensor-zone", "All zones", unique(sensors.flatMap((s) => s.zones)));
  const counts = { ok: 0, warn: 0, bad: 0, off: 0 };
  for (const sensor of sensors) counts[severity(sensor)] += 1;
  byId("sensor-counts").innerHTML = Object.entries(counts)
    .map(([tone, count]) => tag(`${count} ${LABELS[tone].toLowerCase()}`, count ? tone : ""))
    .join(" ");
  byId("sensor-list").innerHTML =
    matching(sensors)
      .map(
        (s) => `
        <a class="entry ${s.sensor_id === selected ? "selected" : ""}" href="#sensors/${esc(s.sensor_id)}">
          <span class="dot ${severity(s)}"></span>
          <span class="grow">${esc(s.sensor_id)} <span class="muted">${esc(s.sensor_type.replace(/_/g, " "))}</span></span>
          <span class="muted">${risk(s) > 0 ? `risk ${risk(s).toFixed(2)}` : ""}</span></a>`,
      )
      .join("") || '<span class="muted">No sensor matches</span>';
}

function limits({ thresholds: t, unit }) {
  if (t.allowed_states) {
    return row("Warning states", esc(t.warning_states?.join(", "))) + row("Critical states", esc(t.critical_states?.join(", ")));
  }
  const range = (low, high) => [low, high].filter((v) => v != null).join(" to ");
  return (
    row("Warning limit", `${t.warning_value ?? range(t.warning_min, t.warning_max)} ${esc(unit)}`) +
    row("Critical limit", `${t.critical_value ?? range(t.critical_min, t.critical_max)} ${esc(unit)}`)
  );
}

function diagnosisRows({ diagnosis: d, decision }) {
  if (!d) return `<p>No problem found. Last decision: ${esc(decision)}.</p>`;
  return (
    row("Problem", esc(d.fault_code || decision)) +
    row("Likely cause", esc(d.cause_code)) +
    row("Reason", esc(d.cause_reason)) +
    row("Known issue", d.specific ? esc(d.matched_issue) : "no entry in the catalog") +
    `<p class="advice"><span class="label">Suggested action</span>${esc(d.recommended_action)}</p>`
  );
}

function predictionRows(ai) {
  if (!ai?.escalation_prediction_available) {
    return row("Prediction", esc(ai?.escalation_not_applicable_reason || "none needed at the moment"));
  }
  return (
    row("Chance to become critical", fixed(ai.escalation_probability * 100, 0, " %")) +
    row("Confidence", esc((ai.confidence_label || "").replace(/_/g, " "))) +
    row(
      "Time until critical",
      ai.time_to_critical_available
        ? `about ${fixed(ai.time_to_critical_s, 0, " s")}`
        : esc(ai.time_to_critical_not_applicable_reason),
    )
  );
}

function drawDetails(sensor) {
  const trend = sensor.investigation || {};
  const { sampling } = sensor;
  byId("sensor-title").innerHTML = `${esc(sensor.sensor_id)} ${tag(LABELS[severity(sensor)], severity(sensor))}`;
  byId("sensor-subtitle").textContent =
    `${sensor.description || ""} · ${sensor.host} on ${sensor.switch} · ${sensor.ip}`;
  const value = typeof sensor.value === "number" ? sensor.value.toFixed(2) : sensor.value;
  byId("sensor-reading").innerHTML =
    row(sensor.parameter || "Value", `<b>${esc(value)} ${sensor.channel_type === "categorical" ? "" : esc(sensor.unit || "")}</b>`) +
    limits(sensor) +
    row("Last reading", sensor.age_s == null ? "—" : `${duration(sensor.age_s)} ago`);
  byId("sensor-diagnosis").innerHTML = diagnosisRows(sensor);
  byId("sensor-trend").innerHTML =
    row("Pattern", esc(trend.classification)) +
    row("Risk score", fixed(trend.risk_score, 2)) +
    row("Lasts for", duration(trend.duration_s)) +
    row("Repetitions", esc(trend.recurrence_count)) +
    predictionRows(sensor.diagnosis?.ai);
  byId("sensor-sampling").innerHTML =
    row("Normal interval", milliseconds(sampling.baseline_s)) +
    row("Requested interval", milliseconds(sampling.requested_s)) +
    row("Confirmed interval", milliseconds(sampling.achieved_s)) +
    row("Reason", esc(sampling.requested_expired ? "request has ended" : sampling.requested_reason));
  byId("sensor-zones").innerHTML =
    sensor.zones
      .map((name) => {
        const zone = data.sensors.zones[name];
        const rising = zone ? `${zone.rising_count} of ${zone.total_members} rising` : "—";
        return row(name.replace(/_/g, " "), `${rising} ${zone?.correlated ? tag("rising together", "warn") : ""}`);
      })
      .join("") || '<span class="muted">Not part of a hazard zone</span>';
}

function drawHistory(sensor) {
  const canvas = byId("sensor-chart");
  const events = byId("sensor-events");
  const points = measured?.sensor_id === sensor.sensor_id ? measured.points || [] : [];
  const changes = points.filter((point) => point.event).slice(-8).reverse();
  events.innerHTML =
    changes
      .map(
        (p) => `<div class="entry"><span class="grow">${p.event === "recovery" ? "Back to normal" : `Changed to ${esc(p.decision)}`}</span>
          <time title="${dateTime(p.ts)}">${clock(p.ts)}</time></div>`,
      )
      .join("") || '<span class="muted">No changes in the stored readings shown above</span>';

  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  const { thresholds: t } = sensor;
  if (!measured?.numeric) {
    points.forEach((point, i) => {
      let color = STATE_COLORS.normal;
      if (t.warning_states?.includes(point.value)) color = STATE_COLORS.warning;
      if (t.critical_states?.includes(point.value)) color = STATE_COLORS.critical;
      ctx.fillStyle = color;
      ctx.fillRect((i / points.length) * width, height / 2 - 14, Math.ceil(width / points.length), 28);
    });
    return;
  }
  const numbers = points.filter((point) => typeof point.value === "number");
  const lines = [
    [t.warning_value ?? t.warning_max, STATE_COLORS.warning],
    [t.critical_value ?? t.critical_max, STATE_COLORS.critical],
  ].filter(([limit]) => limit != null);
  const all = [...numbers.map((point) => point.value), ...lines.map(([limit]) => limit)];
  const low = Math.min(...all);
  const span = Math.max(...all) - low || 1;
  const x = (i) => 4 + (i / Math.max(1, numbers.length - 1)) * (width - 8);
  const y = (value) => height - 10 - ((value - low) / span) * (height - 20);
  ctx.setLineDash([4, 3]);
  for (const [limit, color] of lines) {
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(0, y(limit));
    ctx.lineTo(width, y(limit));
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.strokeStyle = COLORS.blue;
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  numbers.forEach((point, i) => ctx.lineTo(x(i), y(point.value)));
  ctx.stroke();
  numbers.forEach((point, i) => {
    if (!point.event) return;
    ctx.fillStyle = point.event === "recovery" ? STATE_COLORS.normal : STATE_COLORS.critical;
    ctx.beginPath();
    ctx.arc(x(i), y(point.value), 3, 0, 2 * Math.PI);
    ctx.fill();
  });
}

function draw() {
  if (!data.sensors) return;
  const { sensors, head_fresh: fresh } = data.sensors;
  byId("sensor-notice").textContent = fresh ? "" : "The HEAD is not reporting, so the values may be old.";
  drawList(sensors);
  const sensor = sensors.find((s) => s.sensor_id === selected);
  byId("sensor-details").hidden = !sensor;
  byId("sensor-empty").hidden = Boolean(sensor);
  if (!sensor) return;
  drawDetails(sensor);
  drawHistory(sensor);
}

async function loadHistory() {
  const id = selected;
  if (!id) return;
  try {
    const url = `/api/sensors/history?limit=${HISTORY_POINTS}&sensor_id=${encodeURIComponent(id)}`;
    const answer = await getJson(url);
    if (id === selected) measured = answer;
  } catch (error) {
    console.warn(error);
  }
  draw();
}

export default {
  id: "sensors",
  needs: ["sensors"],
  draw,
  open(id) {
    selected = id || selected;
    loadHistory();
  },
  setup() {
    byId("sensor-search").oninput = draw;
    for (const id of ["sensor-state", "sensor-type", "sensor-zone"]) byId(id).onchange = draw;
    setInterval(() => {
      if (!document.hidden && !byId("page-sensors").hidden) loadHistory();
    }, 5000);
  },
};
