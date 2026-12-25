import { COLORS, lineChart } from "../chart.js";
import { data, history, isActive, switchLinks } from "../data.js";
import { byId, card, clock, dateTime, esc, num, openDrawer, rate, row, setOptions, tag } from "../ui.js";

const EVENTS_SHOWN = 6;
const LEVELS = ["NORMAL", "WATCH", "ALERT", "CRITICAL"];

function drawCards() {
  const { status, summary, metrics, topology, anomalies } = data;
  const links = switchLinks();
  const working = links.filter((l) => isActive(l.source) && isActive(l.target)).length;
  const sensors = topology?.hosts.filter((host) => host.id !== "hd").length;
  const detections = anomalies?.summary.detections;
  const complete = status?.connected_switches === status?.expected_switches;
  const throughput = metrics && metrics.totals.rx_rate_kbps + metrics.totals.tx_rate_kbps;
  byId("overview-cards").innerHTML = [
    card(
      "Switches",
      status && `${status.connected_switches} / ${status.expected_switches}`,
      "sending statistics",
      complete ? "ok" : "warn",
    ),
    card("Sensors", sensors, "configured; the HEAD is separate"),
    card("Switch links", status && topology && `${working} / ${links.length}`, "both ends reporting"),
    card("Flow rules", summary && num(summary.flows), "seen recently"),
    card(
      "Throughput",
      metrics && (metrics.fresh ? rate(throughput) : "—"),
      metrics && !metrics.fresh ? "no current port data" : "RX + TX of all ports",
    ),
    card(
      "Traffic anomalies",
      detections == null ? null : num(detections),
      "samples in the newest 100,000",
      detections ? "bad" : "ok",
    ),
  ].join("");
}

function drawHealth() {
  const { status, adaptive, arbiter } = data;
  if (!status) return;
  const lines = [
    row("Network", tag(status.network_status, status.network_status)),
    row("Controller", status.controller_listener ? tag("listening", "ok") : tag("down", "bad")),
    row("Database", status.database_available ? tag("available", "ok") : tag("unavailable", "bad")),
    row("Switches", status.connected_switch_ids.map((n) => `s${n}`).join(" ") || "none"),
  ];
  if (adaptive) {
    const effective = arbiter?.effective_polling_s;
    const overridden = effective != null && effective < adaptive.polling_interval;
    lines.push(row("Link load", tag(adaptive.state, adaptive.state)));
    lines.push(
      row(
        "Polling",
        overridden
          ? `${adaptive.polling_interval} s → ${effective} s (hazard zone)`
          : `${adaptive.polling_interval} s`,
      ),
    );
  }
  if (arbiter?.zones) {
    const levels = Object.values(arbiter.zones).map((zone) => LEVELS.indexOf(zone.level));
    const worst = LEVELS[Math.max(0, ...levels)];
    lines.push(row("Highest zone level", tag(worst, worst)));
  }
  byId("overview-health").innerHTML = lines.join("");
}

function showEvent(event) {
  openDrawer(
    event.event_type,
    [
      row("Time", dateTime(event.timestamp)),
      row("Switch", `s${event.switch_id}`),
      row("Sensor", esc(event.sensor_id)),
      row("Sensor type", esc(event.sensor_type)),
      row("Source MAC", esc(event.src_mac)),
      row("Destination MAC", esc(event.dst_mac)),
      row("Ports", `${esc(event.input_port)} → ${esc(event.output_port)}`),
      row("Priority", esc(event.priority)),
    ].join(""),
  );
}

function drawEvents() {
  const events = data.events || [];
  setOptions("event-type", "All events", [...new Set(events.map((e) => e.event_type))].sort().map((t) => [t, t]));
  setOptions("event-switch", "All switches", (data.topology?.switches || []).map((s) => [s.id.slice(1), s.id]));
  const type = byId("event-type").value;
  const number = byId("event-switch").value;
  const text = byId("event-search").value.trim().toLowerCase();
  const matches = events.filter(
    (e) =>
      (!type || e.event_type === type) &&
      (!number || String(e.switch_id) === number) &&
      [e.sensor_id, e.sensor_ip, e.src_mac, e.dst_mac, e.event_type].join(" ").toLowerCase().includes(text),
  );
  const shown = matches.slice(0, EVENTS_SHOWN);
  byId("event-count").textContent = `${shown.length} of ${matches.length}`;
  const list = byId("event-list");
  list.innerHTML =
    shown
      .map(
        (e, i) => `
        <button class="entry" data-event="${i}">${tag(e.event_type)}
          <span class="grow">s${esc(e.switch_id)} ${esc(e.sensor_id || e.sensor_ip || e.src_mac || "")}</span>
          <time>${clock(e.timestamp)}</time></button>`,
      )
      .join("") || '<span class="muted">No matching events</span>';
  list.querySelectorAll("[data-event]").forEach((button) => {
    button.onclick = () => showEvent(shown[Number(button.dataset.event)]);
  });
}

function drawAnomalies() {
  if (!data.anomalies) return;
  const sensors = new Map();
  for (const sample of data.anomalies.detections) {
    const name = sample.sensor_id || sample.sensor_ip;
    if (!sensors.has(name)) sensors.set(name, { ...sample, name, count: 0 });
    sensors.get(name).count += 1;
  }
  byId("anomaly-list").innerHTML =
    [...sensors.values()]
      .slice(0, 6)
      .map(
        (s) => `
        <div class="entry">${tag(`${Number(s.rate_multiplier || 0).toFixed(1)}×`, "warn")}
          <span class="grow">${esc(s.name)} <span class="muted">${rate(s.observed_rate_kbps)}, ${s.count} samples</span></span>
          <time>${clock(s.timestamp)}</time></div>`,
      )
      .join("") || '<span class="muted">No sensor is sending more than usual</span>';
}

export default {
  id: "overview",
  needs: ["summary", "events", "anomalies"],
  setup() {
    for (const id of ["event-type", "event-switch"]) byId(id).onchange = drawEvents;
    byId("event-search").oninput = drawEvents;
  },
  draw() {
    drawCards();
    drawHealth();
    drawEvents();
    drawAnomalies();
    lineChart("overview-chart", [{ values: history.total, color: COLORS.blue, fill: true }]);
  },
};
