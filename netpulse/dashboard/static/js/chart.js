// A line chart on a canvas. series: [{ values, color, fill }]

import { byId, rate } from "./ui.js";

export const COLORS = { blue: "#3b8eff", purple: "#a277ff", green: "#22c493" };
const MARGIN = { top: 10, right: 6, bottom: 16, left: 52 };
const GRID_LINES = 3;

export function lineChart(id, series, format = rate) {
  const canvas = byId(id);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.font = "10px monospace";

  const plotWidth = width - MARGIN.left - MARGIN.right;
  const plotHeight = height - MARGIN.top - MARGIN.bottom;
  const highest = Math.max(0, ...series.flatMap((line) => line.values)) * 1.1 || 1;
  const y = (value) => MARGIN.top + plotHeight * (1 - value / highest);
  const x = (index, count) => MARGIN.left + (plotWidth * index) / (count - 1);

  if (series.every((line) => line.values.length < 2)) {
    ctx.fillStyle = "#8b8b8b";
    ctx.textAlign = "center";
    ctx.fillText("Collecting…", MARGIN.left + plotWidth / 2, MARGIN.top + plotHeight / 2);
    return;
  }

  ctx.textAlign = "right";
  for (let i = 0; i <= GRID_LINES; i++) {
    const value = (highest * i) / GRID_LINES;
    ctx.strokeStyle = "#232323";
    ctx.beginPath();
    ctx.moveTo(MARGIN.left, y(value));
    ctx.lineTo(MARGIN.left + plotWidth, y(value));
    ctx.stroke();
    ctx.fillStyle = "#8b8b8b";
    ctx.fillText(format(value).replace(" kbps", "k").replace(" Mbps", "M"), MARGIN.left - 5, y(value) + 3);
  }

  for (const { values, color, fill } of series) {
    if (values.length < 2) continue;
    ctx.beginPath();
    values.forEach((value, i) => ctx.lineTo(x(i, values.length), y(value)));
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    if (fill) {
      ctx.lineTo(MARGIN.left + plotWidth, y(0));
      ctx.lineTo(MARGIN.left, y(0));
      ctx.fillStyle = `${color}22`;
      ctx.fill();
    }
  }
}
