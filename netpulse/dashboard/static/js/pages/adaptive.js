import { COLORS, lineChart } from "../chart.js";
import { data, history } from "../data.js";
import { byId, card, clock, esc, fixed, num, row, tag } from "../ui.js";

const seconds = (value) => (value == null ? "—" : `${value} s`);

function drawBackup(status) {
  if (!status?.available) {
    byId("backup-status").innerHTML = '<span class="muted">The controller has not published a status</span>';
    return;
  }
  const active = status.state === "ACTIVE";
  let state = tag("PRIMARY IN USE", "ok");
  if (active) state = tag("BACKUP IN USE", "warn");
  if (!status.enabled) state = tag("SWITCHED OFF");
  const events = [
    ...status.events.map((e) => [e.ts, `${e.event} at ${fixed(e.util, 1, " %")} load`]),
    ...status.link_events.map((e) => [e.ts, `${e.event} ${e.detail || ""}`]),
  ].sort((a, b) => b[0] - a[0]);
  byId("backup-status").innerHTML =
    row("State", state) +
    row("Primary", `${esc(status.primary)}, ${status.link_state}, ${fixed(status.primary_util_pct, 1, " %")} load`) +
    row("Backup", esc(status.backup)) +
    row("Switches over", `at ${status.activate_util_pct} % load or when the link fails`) +
    row("Returns", `below ${status.deactivate_util_pct} % load`) +
    row("Sensors moved", active ? num(status.rerouted_sensors.length) : "none") +
    events
      .slice(0, 5)
      .map(([ts, text]) => `<div class="entry"><span class="grow">${esc(text)}</span><time>${clock(ts)}</time></div>`)
      .join("");
}

export default {
  id: "adaptive",
  needs: ["backup"],
  setup() {},
  draw() {
    const { adaptive, arbiter, backup } = data;
    drawBackup(backup);
    if (!adaptive) return;
    const effective = arbiter?.effective_polling_s ?? adaptive.polling_interval;
    byId("adaptive-cards").innerHTML = [
      card("Link load", adaptive.state, "", adaptive.state),
      card("Controller interval", seconds(adaptive.polling_interval), "from the link load"),
      card("Interval in effect", seconds(effective), "shorter while a hazard zone is at risk"),
      card("State changes", num(adaptive.transitions), "since the controller started"),
    ].join("");
    byId("load-bar").style.width = `${Math.min(100, adaptive.utilization)}%`;
    byId("load-bar").className = adaptive.state;
    byId("load-text").textContent =
      `${fixed(adaptive.utilization, 1, " %")} of ${adaptive.capacity_mbps} Mbps ` +
      `(${fixed(adaptive.rate_mbps, 2)} Mbps on s${adaptive.switch}, ports ${adaptive.ports.join(", ")})`;
    lineChart(
      "adaptive-chart",
      [
        { values: history.nativeInterval, color: COLORS.blue },
        { values: history.effectiveInterval, color: COLORS.purple },
      ],
      (value) => `${value.toFixed(1)} s`,
    );
  },
};
