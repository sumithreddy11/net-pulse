// Small helpers for text, tables and messages.

export const byId = (id) => document.getElementById(id);

const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export const esc = (text) => String(text ?? "—").replace(/[&<>"']/g, (c) => ENTITIES[c]);

export const num = (value) => (value == null ? "—" : Number(value).toLocaleString());

export const fixed = (value, digits, unit = "") =>
  value == null ? "—" : Number(value).toFixed(digits) + unit;

export const rate = (kbps) => {
  if (kbps == null) return "—";
  return kbps >= 1000 ? `${(kbps / 1000).toFixed(2)} Mbps` : `${kbps.toFixed(1)} kbps`;
};

export const clock = (seconds) =>
  seconds ? new Date(seconds * 1000).toLocaleTimeString() : "—";

export const dateTime = (seconds) =>
  seconds ? new Date(seconds * 1000).toLocaleString() : "—";

export const duration = (seconds) => {
  if (seconds == null) return "—";
  const s = Math.max(0, seconds);
  if (s < 120) return `${s.toFixed(0)} s`;
  if (s < 7200) return `${(s / 60).toFixed(0)} min`;
  if (s < 172800) return `${(s / 3600).toFixed(0)} h`;
  return `${(s / 86400).toFixed(0)} days`;
};

export const tag = (text, tone = "") => `<span class="tag ${tone}">${esc(text)}</span>`;

export const row = (label, html) =>
  `<div class="row"><span>${esc(label)}</span><span>${html}</span></div>`;

export const card = (label, value, note = "", tone = "") => `
  <div class="card stat">
    <div class="label">${esc(label)}</div>
    ${value == null ? '<div class="skeleton"></div>' : `<div class="big ${tone}">${esc(value)}</div>`}
    <div class="note">${esc(note)}</div>
  </div>`;

// columns: [title, row => html, sort key]. onClick receives the clicked row.
export function fillTable(id, columns, rows, onClick) {
  const table = byId(id);
  const head = columns.map(([title, , key]) => `<th data-key="${key || ""}">${title}</th>`);
  const body = rows.map(
    (item, i) =>
      `<tr data-row="${i}">${columns.map(([, cell]) => `<td>${cell(item)}</td>`).join("")}</tr>`,
  );
  const empty = `<tr><td colspan="${columns.length}" class="muted">No records</td></tr>`;
  table.innerHTML = `<tr>${head.join("")}</tr>${body.join("") || empty}`;
  table.classList.toggle("clickable", Boolean(onClick));
  if (onClick) {
    table.querySelectorAll("tr[data-row]").forEach((line) => {
      line.onclick = () => onClick(rows[Number(line.dataset.row)]);
    });
  }
}

export function bars(id, items) {
  const most = Math.max(1e-9, ...items.map((item) => item.value));
  byId(id).innerHTML =
    items
      .map(
        ({ label, value }) => `
        <div class="bar"><span>${esc(label)}</span>
          <b><i style="width:${(value / most) * 100}%"></i></b><em>${rate(value)}</em></div>`,
      )
      .join("") || '<span class="muted">No data</span>';
}

export function setOptions(id, firstLabel, options) {
  const select = byId(id);
  const wanted = options.map(([value]) => String(value)).join("|");
  if (select.dataset.options === wanted) return;
  const chosen = select.value;
  select.dataset.options = wanted;
  select.innerHTML =
    `<option value="">${esc(firstLabel)}</option>` +
    options.map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join("");
  select.value = options.some(([value]) => String(value) === chosen) ? chosen : "";
}

export function toast(message) {
  const box = document.createElement("div");
  box.textContent = message;
  byId("toasts").appendChild(box);
  setTimeout(() => box.remove(), 3500);
}

export function openDrawer(title, html) {
  byId("drawer-body").innerHTML = `<h3>${esc(title)}</h3>${html}`;
  byId("drawer").classList.add("open");
}

export const closeDrawer = () => byId("drawer").classList.remove("open");
