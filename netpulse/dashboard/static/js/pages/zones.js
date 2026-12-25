import { data } from "../data.js";
import { byId, clock, esc, fillTable, fixed, num, row, tag } from "../ui.js";

const STATE_TONES = { NORMAL: "ok", WARNING: "warn", CRITICAL: "bad", ONLINE: "ok", OFFLINE: "bad" };

function showValue({ value, unit }) {
  if (value == null) return "—";
  return `${esc(typeof value === "number" ? value.toFixed(2) : value)} ${esc(unit || "")}`;
}

function drawZones({ zones, measurements }) {
  const names = Object.fromEntries(Object.entries(measurements).map(([ip, m]) => [ip, m.sensor_id]));
  byId("zone-list").innerHTML =
    Object.entries(zones)
      .map(([name, zone]) => {
        const members = (zone.hard || []).map((ip) => names[ip] || ip).join(", ");
        const since = zone.level === "NORMAL" ? "" : ` since ${clock(zone.since)}`;
        return row(name.replace(/_/g, " "), `${esc(members + since)} ${tag(zone.level, zone.level)}`);
      })
      .join("") || '<span class="muted">No zones are configured</span>';
}

function drawCommand({ command, effective_polling_s: effective }) {
  const escalated = command.escalate_ips || [];
  byId("zone-command").innerHTML =
    row("Polling at least every", command.polling_floor_s ? `${command.polling_floor_s} s` : "no limit") +
    row("Interval in effect", effective ? `${effective} s` : "—") +
    row("Sensors given priority", num(escalated.length)) +
    row("Command number", num(command.seq));
}

function drawScheduler(stats) {
  if (stats?.executions == null) return;
  byId("zone-scheduler").innerHTML =
    row("Reviews", num(stats.executions)) +
    row("Sensors ranked", num(stats.last_ranked_count)) +
    row("Failed reviews", num(stats.errors)) +
    row("Receive buffer in use", fixed(stats.congestion * 100, 1, " %")) +
    row("Packets dropped", num(stats.udp_cumulative_drops));
}

export default {
  id: "zones",
  needs: ["decisions", "scheduler"],
  setup() {},
  draw() {
    const { arbiter, decisions, scheduler } = data;
    byId("zone-notice").textContent = arbiter?.available === false ? arbiter.reason : "";
    drawScheduler(scheduler);
    if (arbiter?.available) {
      drawZones(arbiter);
      drawCommand(arbiter);
      fillTable(
        "zone-table",
        [
          ["Sensor", (s) => `<a href="#sensors/${esc(s.sensor_id)}">${esc(s.sensor_id)}</a>`],
          ["Connection", (s) => tag(s.communication_state, STATE_TONES[s.communication_state])],
          ["Reading", (s) => tag(s.measurement_state, STATE_TONES[s.measurement_state] || "warn")],
          ["Value", showValue],
          ["Trend", (s) => esc(s.investigation?.classification)],
          ["Likely cause", (s) => esc(s.context)],
        ],
        Object.values(arbiter.measurements).sort((a, b) => a.sensor_id.localeCompare(b.sensor_id)),
      );
    }
    byId("zone-decisions").innerHTML =
      (decisions?.decisions || [])
        .map(
          (d) => `
          <div class="entry"><span class="grow">${tag(d.kind)} ${esc(d.trigger)}
            <div class="muted">${esc(d.action)}${d.outcome ? `. ${esc(d.outcome)}` : ""}</div></span>
            <time>${clock(d.ts)}</time></div>`,
        )
        .join("") || '<span class="muted">No decisions yet</span>';
  },
};
