import { data } from "../data.js";
import { byId, esc, fillTable, num, setOptions, tag } from "../ui.js";

const PAGE_SIZE = 25;
const PRIORITIES = {
  escalated: (priority) => priority >= 200,
  sensor: (priority) => priority >= 100 && priority < 200,
};
const view = { page: 0, sort: "switch", direction: 1 };

function draw() {
  const flows = data.flows;
  if (!flows) return;
  setOptions("flow-switch", "All switches", [...new Set(flows.map((f) => f.switch))].sort().map((n) => [n, `s${n}`]));
  const number = byId("flow-switch").value;
  const priority = PRIORITIES[byId("flow-priority").value];
  const text = byId("flow-search").value.trim().toLowerCase();
  const matches = flows
    .filter(
      (f) =>
        (!number || String(f.switch) === number) &&
        (!priority || priority(f.priority)) &&
        [f.src_mac, f.dst_mac, f.in_port, f.out_port].join(" ").toLowerCase().includes(text),
    )
    .sort((a, b) => ((a[view.sort] > b[view.sort]) - (a[view.sort] < b[view.sort])) * view.direction);
  const pages = Math.max(1, Math.ceil(matches.length / PAGE_SIZE));
  view.page = Math.min(view.page, pages - 1);
  byId("flow-count").textContent = `${num(matches.length)} of ${num(flows.length)} rules`;
  byId("flow-page").textContent = `Page ${view.page + 1} of ${pages}`;
  byId("flow-previous").disabled = view.page === 0;
  byId("flow-next").disabled = view.page >= pages - 1;
  fillTable(
    "flow-table",
    [
      ["Switch", (f) => `s${f.switch}`, "switch"],
      ["Source", (f) => esc(f.src_mac), "src_mac"],
      ["Destination", (f) => esc(f.dst_mac), "dst_mac"],
      ["Ports", (f) => `${esc(f.in_port)} → ${esc(f.out_port)}`],
      ["Priority", (f) => tag(f.priority, f.priority >= 200 ? "bad" : ""), "priority"],
      ["Packets", (f) => num(f.packets), "packets"],
      ["Bytes", (f) => num(f.bytes), "bytes"],
      ["Age", (f) => `${num(f.duration)} s`, "duration"],
    ],
    matches.slice(view.page * PAGE_SIZE, (view.page + 1) * PAGE_SIZE),
  );
  const sorted = byId("flow-table").querySelector(`th[data-key="${view.sort}"]`);
  sorted.classList.add(view.direction > 0 ? "ascending" : "descending");
}

export default {
  id: "flows",
  needs: ["flows"],
  draw,
  setup() {
    const restart = () => {
      view.page = 0;
      draw();
    };
    byId("flow-search").oninput = restart;
    byId("flow-switch").onchange = restart;
    byId("flow-priority").onchange = restart;
    byId("flow-previous").onclick = () => {
      view.page -= 1;
      draw();
    };
    byId("flow-next").onclick = () => {
      view.page += 1;
      draw();
    };
    byId("flow-table").addEventListener("click", ({ target }) => {
      const key = target.dataset.key;
      if (!key) return;
      view.direction = view.sort === key ? -view.direction : 1;
      view.sort = key;
      draw();
    });
  },
};
