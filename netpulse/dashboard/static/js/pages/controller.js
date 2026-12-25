import { COLORS, lineChart } from "../chart.js";
import { data, history } from "../data.js";
import { byId, card, fixed, num } from "../ui.js";

export default {
  id: "controller",
  needs: ["summary"],
  setup() {},
  draw() {
    const { status, summary, controller } = data;
    const metrics = controller?.available ? controller : null;
    byId("controller-cards").innerHTML = [
      card(
        "Controller",
        status && (status.controller_listener ? "Listening" : "Down"),
        "OpenFlow 1.3",
        status?.controller_listener ? "ok" : "bad",
      ),
      card("CPU", controller && fixed(metrics?.cpu_percent, 1, " %"), "controller process"),
      card("Memory", controller && fixed(metrics?.rss_mb, 1, " MB"), "controller process"),
      card("Rules sent", controller && fixed(metrics?.flowmod_rate, 2, " /s"), "FlowMod messages"),
      card("Packet-In rate", summary && fixed(summary.packet_in_rate, 1, " /s"), "average of 30 s"),
      card("Packet-In", summary && num(summary.packet_ins), "in the newest 100,000 events"),
      card("Packet-Out", summary && num(summary.packet_outs), "in the newest 100,000 events"),
      card("Known devices", summary && num(summary.learned_macs), "MAC addresses, HEAD included"),
    ].join("");
    byId("controller-note").textContent = metrics ? "" : controller?.reason || "";
    lineChart("controller-cpu", [{ values: history.cpu, color: COLORS.blue, fill: true }], (v) => `${v.toFixed(1)}%`);
    lineChart("controller-memory", [{ values: history.memory, color: COLORS.purple, fill: true }], (v) => `${v.toFixed(0)}MB`);
    lineChart("controller-flowmods", [{ values: history.flowmods, color: COLORS.green, fill: true }], (v) => `${v.toFixed(1)}/s`);
  },
};
