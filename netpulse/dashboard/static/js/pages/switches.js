import { data, isActive, portsBySwitch } from "../data.js";
import { byId, fillTable, num, rate, tag } from "../ui.js";

const TONES = { VALID: "ok", BASELINE: "warn", STALE: "warn", RESET_REJECTED: "bad" };
let selected = null;

function draw() {
  if (!data.metrics) return;
  const groups = portsBySwitch();
  selected ??= Object.keys(groups)[0] ?? null;
  byId("switch-cards").innerHTML = Object.entries(groups)
    .map(([number, ports]) => {
      const total = ports.reduce((sum, p) => sum + p.rx_rate + p.tx_rate, 0);
      const drops = ports.reduce((sum, p) => sum + p.rx_drops + p.tx_drops, 0);
      return `
        <button class="card stat ${number === selected ? "selected" : ""}" data-switch="${number}">
          <div class="label"><span class="dot ${isActive(`s${number}`) ? "ok" : "bad"}"></span> s${number}</div>
          <div class="big">${rate(total)}</div>
          <div class="note">${ports.length} ports, ${num(drops)} drops</div>
        </button>`;
    })
    .join("");
  byId("switch-cards").querySelectorAll("[data-switch]").forEach((button) => {
    button.onclick = () => {
      selected = button.dataset.switch;
      draw();
    };
  });
  byId("switch-title").textContent = selected ? `Ports of s${selected}` : "No switch is reporting";
  fillTable(
    "switch-table",
    [
      ["Port", (p) => p.port],
      ["Rate", (p) => tag(p.rate_status.replace("_", " "), TONES[p.rate_status])],
      ["RX rate", (p) => rate(p.rx_rate)],
      ["TX rate", (p) => rate(p.tx_rate)],
      ["RX packets", (p) => num(p.rx_packets)],
      ["TX packets", (p) => num(p.tx_packets)],
      ["RX bytes", (p) => num(p.rx_bytes)],
      ["TX bytes", (p) => num(p.tx_bytes)],
      ["Drops", (p) => num(p.rx_drops + p.tx_drops)],
    ],
    groups[selected] || [],
  );
}

export default { id: "switches", needs: [], setup() {}, draw };
