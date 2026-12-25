import { data, isActive, portMetrics } from "../data.js";
import { createView } from "../view3d.js";
import { byId, esc, num, openDrawer, rate, row, tag } from "../ui.js";

let view = null;
let shownLayout = "";

const portOf = (from, to) => data.topology.layout.pm[from]?.[to];
const linkMetrics = (link) => {
  const [near, far] = link.source[0] === "s" ? [link.source, link.target] : [link.target, link.source];
  return { near, far, port: portMetrics(Number(near.slice(1)), portOf(near, far)) };
};

function showSwitch(id) {
  const number = Number(id.slice(1));
  const ports = (data.metrics?.ports || []).filter((port) => port.switch === number);
  const total = ports.reduce((sum, port) => sum + port.rx_rate + port.tx_rate, 0);
  openDrawer(
    `Switch ${id}`,
    row("Statistics", isActive(id) ? tag("current", "ok") : tag("none recently", "bad")) +
      row("Throughput", rate(total)) +
      "<h4>Ports</h4>" +
      ports
        .map((p) => row(`Port ${p.port}`, `${rate(p.rx_rate + p.tx_rate)}, ${num(p.rx_drops + p.tx_drops)} drops`))
        .join(""),
  );
}

function showHost(id) {
  const host = data.topology.hosts.find((entry) => entry.id === id);
  const link = data.topology.links.find((l) => l.target === id || l.source === id);
  const { near, port } = linkMetrics(link);
  openDrawer(
    host.label,
    (host.name ? row("Host", esc(host.name)) : "") +
      row("IP address", esc(host.ip)) +
      row("Connected to", `${near}, port ${esc(portOf(near, id))}`) +
      row("Receives", rate(port?.tx_rate)) +
      row("Sends", rate(port?.rx_rate)),
  );
}

function showLink(link) {
  const { near, far, port } = linkMetrics(link);
  openDrawer(
    `Link ${link.source} ↔ ${link.target}`,
    row(`${near} port`, esc(portOf(near, far))) +
      row(`${near} → ${far}`, rate(port?.tx_rate)) +
      row(`${far} → ${near}`, rate(port?.rx_rate)) +
      (isRoute(link) ? row("Role", "part of the backup path") : ""),
  );
}

const isRoute = (link) =>
  data.topology.layout.rt.some(
    ([a, b]) => (a === link.source && b === link.target) || (b === link.source && a === link.target),
  );

const linkRate = (link) => {
  const { port } = linkMetrics(link);
  return port ? port.rx_rate + port.tx_rate : 0;
};

export default {
  id: "topology",
  needs: ["backup"],
  setup() {
    byId("view-reset").onclick = () => view?.reset();
    byId("view-in").onclick = () => view?.zoom(0.8);
    byId("view-out").onclick = () => view?.zoom(1.25);
    byId("view-route").onclick = (event) => {
      event.currentTarget.classList.toggle("on");
      this.draw();
    };
  },
  draw() {
    const { topology, backup } = data;
    if (!topology) return;
    byId("topology-size").textContent =
      `${topology.switches.length} switches, ${topology.hosts.length} hosts, ${topology.links.length} links`;
    if (backup?.available) {
      const active = backup.state === "ACTIVE";
      byId("topology-path").innerHTML =
        row("Path in use", active ? tag(backup.backup, "warn") : tag(backup.primary, "ok")) +
        row("Primary link", tag(backup.link_state, backup.link_state === "UP" ? "ok" : "bad"));
    }
    if (!view) {
      try {
        view = createView(byId("topology-view"), {
          onNode: (id) => (id[0] === "s" ? showSwitch(id) : showHost(id)),
          onLink: showLink,
        });
      } catch (error) {
        console.warn("3D view unavailable:", error);
        byId("topology-view").hidden = true;
        byId("topology-fallback").hidden = false;
        view = { setLayout() {}, update() {}, reset() {}, zoom() {} };
      }
    }
    const layout = JSON.stringify(topology.layout);
    if (layout !== shownLayout) view.setLayout(topology.layout);
    shownLayout = layout;
    const showRoute = byId("view-route").classList.contains("on");
    view.update(topology, { isActive, linkRate, isRoute: (link) => showRoute && isRoute(link) });
  },
};
