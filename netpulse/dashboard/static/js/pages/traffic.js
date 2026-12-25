import { COLORS, lineChart } from "../chart.js";
import { data, history, portsBySwitch } from "../data.js";
import { bars, byId, card, num, rate } from "../ui.js";

const load = (port) => port.rx_rate + port.tx_rate;

export default {
  id: "traffic",
  needs: [],
  setup() {},
  draw() {
    const { metrics } = data;
    if (!metrics) return;
    const { rx_rate_kbps: rx, tx_rate_kbps: tx, drops } = metrics.totals;
    byId("traffic-cards").innerHTML = [
      card("Total", rate(rx + tx)),
      card("Received", rate(rx)),
      card("Sent", rate(tx)),
      card("Peak", rate(Math.max(0, ...history.total)), "since the page was opened"),
      card("Dropped packets", num(drops), "all ports", drops ? "warn" : ""),
    ].join("");
    lineChart("traffic-total", [{ values: history.total, color: COLORS.blue, fill: true }]);
    lineChart("traffic-directions", [
      { values: history.rx, color: COLORS.blue },
      { values: history.tx, color: COLORS.purple },
    ]);
    bars(
      "traffic-switches",
      Object.entries(portsBySwitch()).map(([number, ports]) => ({
        label: `s${number}`,
        value: ports.reduce((sum, port) => sum + load(port), 0),
      })),
    );
    const busiest = [...metrics.ports].sort((a, b) => load(b) - load(a)).slice(0, 8);
    bars(
      "traffic-ports",
      busiest.map((port) => ({ label: `s${port.switch}:${port.port}`, value: load(port) })),
    );
  },
};
