import { getJson } from "../data.js";
import { byId, esc, fillTable, fixed, row, tag } from "../ui.js";

let types = [];

async function post(url, body) {
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return await response.json();
  } catch {
    return { ok: false, error: "The dashboard gave no usable answer" };
  }
}

function setState(text, tone = "") {
  byId("extender-state").innerHTML = text ? tag(text, tone) : "";
}

// "Apply" carries out the last preview, so every change needs a new one.
function invalidate() {
  byId("extender-apply").disabled = true;
  byId("extender-plan").hidden = true;
  setState("");
}

function addGroup() {
  const group = document.createElement("div");
  group.className = "toolbar group";
  group.innerHTML = `
    <select aria-label="Sensor type">${types.map((t) => `<option>${esc(t)}</option>`).join("")}</select>
    <input type="number" min="1" max="20" value="1" aria-label="Number of sensors">
    <button class="button">Remove</button>`;
  group.querySelector("button").onclick = () => {
    group.remove();
    invalidate();
  };
  byId("extender-groups").appendChild(group);
  invalidate();
}

function request() {
  const sensors = {};
  document.querySelectorAll("#extender-groups .group").forEach((group) => {
    const type = group.querySelector("select").value;
    sensors[type] = (sensors[type] || 0) + Number(group.querySelector("input").value);
  });
  return { add_switches: Number(byId("extender-switches").value), add_sensors: sensors };
}

async function preview() {
  invalidate();
  setState("Planning…");
  const plan = await post("/api/topology/preview", request());
  if (!plan.ok) {
    setState(plan.error, "bad");
    return;
  }
  byId("extender-plan").hidden = false;
  byId("extender-result").innerHTML = "";
  fillTable(
    "extender-placements",
    [
      ["Sensor", (p) => esc(p.sensor_id)],
      ["Type", (p) => esc(p.sensor_type)],
      ["Switch", (p) => esc(p.switch)],
    ],
    plan.placements,
  );
  const load = plan.load_comparison;
  byId("extender-load").innerHTML =
    row("New switches", esc(plan.new_switches.join(", ") || "none")) +
    (load
      ? row("Load difference between switches", fixed(load.optimized_spread, 1, " kbps")) +
        row("When taking switches in turn", fixed(load.round_robin_spread, 1, " kbps"))
      : "");
  byId("extender-commands").textContent = plan.shell_plan.join("\n");
  const changes = plan.new_switches.length + plan.placements.length > 0;
  byId("extender-apply").disabled = !changes;
  setState(changes ? "Nothing has been changed yet" : "Nothing to add");
}

async function apply() {
  if (!window.confirm("Add these devices to the running network? The HEAD restarts briefly.")) return;
  byId("extender-apply").disabled = true;
  setState("Applying…");
  const result = await post("/api/topology/apply", {});
  byId("extender-result").innerHTML = (result.phases || [])
    .map((phase) =>
      row(phase.phase.replace(/_/g, " "), `${esc(phase.detail || phase.error)} ${tag(phase.ok ? "done" : "failed", phase.ok ? "ok" : "bad")}`),
    )
    .join("");
  if (result.ok) setState("The network was extended", "ok");
  else setState(result.error || "The network was not extended completely", "bad");
}

export default {
  id: "extender",
  needs: [],
  draw() {},
  async setup() {
    byId("extender-add").onclick = addGroup;
    byId("extender-switches").oninput = invalidate;
    byId("extender-groups").oninput = invalidate;
    byId("extender-preview").onclick = preview;
    byId("extender-apply").onclick = apply;
    const answer = await getJson("/api/topology/sensor_types");
    types = answer.sensor_types;
    byId("extender-form").hidden = !answer.supported;
    byId("extender-unsupported").hidden = answer.supported;
    addGroup();
  },
};
