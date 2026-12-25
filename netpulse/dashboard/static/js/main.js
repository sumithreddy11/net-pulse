// Navigation and the refresh loop.

import { data, getJson, refresh } from "./data.js";
import adaptive from "./pages/adaptive.js";
import controller from "./pages/controller.js";
import extender from "./pages/extender.js";
import flows from "./pages/flows.js";
import incidents from "./pages/incidents.js";
import logs from "./pages/logs.js";
import overview from "./pages/overview.js";
import sensors from "./pages/sensors.js";
import switches from "./pages/switches.js";
import topology from "./pages/topology.js";
import traffic from "./pages/traffic.js";
import zones from "./pages/zones.js";
import { byId, clock, closeDrawer, toast } from "./ui.js";

const REFRESH_MS = 3000;

const PAGES = [
  overview,
  topology,
  traffic,
  flows,
  switches,
  adaptive,
  zones,
  incidents,
  sensors,
  controller,
  logs,
  extender,
];

let current = overview;
let busy = false;

function drawHeader() {
  const { status, error, updated } = data;
  const state = status?.network_status || "NO DATA";
  byId("network-state").textContent = state;
  byId("network-state").className = `tag ${state}`;
  byId("updated").textContent = error ? `Data error: ${error}` : `Updated ${clock(updated / 1000)}`;
}

function draw() {
  drawHeader();
  try {
    current.draw();
  } catch (problem) {
    console.error(current.id, problem);
  }
}

async function update(force = false) {
  if (busy && !force) return;
  busy = true;
  try {
    await refresh(current.needs, force);
    draw();
  } finally {
    busy = false;
  }
}

function openPage() {
  const [id, detail] = window.location.hash.slice(1).split("/");
  current = PAGES.find((page) => page.id === id) || overview;
  document.querySelectorAll("main > section").forEach((section) => {
    section.hidden = section.id !== `page-${current.id}`;
  });
  document.querySelectorAll("nav a").forEach((link) => {
    link.classList.toggle("current", link.hash === `#${current.id}`);
  });
  const title = document.querySelector("nav a.current span").textContent;
  byId("title").textContent = title;
  document.title = `${title} · NET PULSE`;
  closeDrawer();
  current.open?.(detail);
  draw();
  update(true);
}

PAGES.forEach((page) => page.setup());
byId("menu").onclick = () => document.body.classList.toggle("narrow");
byId("refresh").onclick = () => update(true).then(() => toast("Refreshed"));
byId("drawer-close").onclick = closeDrawer;
document.addEventListener("keydown", (event) => event.key === "Escape" && closeDrawer());
window.addEventListener("hashchange", openPage);
window.addEventListener("resize", draw);
getJson("/api/network").then((network) => {
  byId("network-name").textContent = network.label;
});
openPage();
setInterval(() => document.hidden || update(), REFRESH_MS);
