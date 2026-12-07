// 2D graphing geometry. Sampling, ticks and the drawing scene live here so the
// canvas renderer, the SVG exporter and the PDF exporter share one definition.

import { AngleMode, compile } from "./expr";
import { buildPdf, canvasToJpeg } from "./pdf";
import { saveFile } from "./save";

export interface Viewport {
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
}

export interface Size {
  width: number;
  height: number;
}

export type LayerKind = "function" | "parametric" | "polar" | "implicit" | "points";
export type Derived = "none" | "derivative" | "integral";

export interface GraphLayer {
  id: string;
  kind: LayerKind;
  color: string;
  visible: boolean;
  /** function: y = f(x) · polar: r(θ) · parametric: x(t) · implicit: F(x, y) · points: label */
  f: string;
  /** parametric: y(t) · implicit: target value c · points: not used */
  g: string;
  /** scatter data, one "x,y" pair per line */
  data: string;
  t0: number;
  t1: number;
  derive: Derived;
}

export interface SceneOptions {
  grid: boolean;
  labels: boolean;
  minorGrid: boolean;
  gridStyle: "lines" | "dots";
}

export interface Pt {
  x: number;
  y: number;
}

interface Polyline {
  pts: Pt[];
  color: string;
  width: number;
  dash: boolean;
}

export interface Scene {
  width: number;
  height: number;
  view: Viewport;
  background: string;
  gridLines: { x1: number; y1: number; x2: number; y2: number; major: boolean }[];
  axes: { x1: number; y1: number; x2: number; y2: number }[];
  labels: { x: number; y: number; text: string; align: "left" | "center" | "right"; baseline: "top" | "middle" | "bottom" }[];
  paths: { d: string; color: string; width: number; dash: boolean }[];
  dots: { x: number; y: number; color: string; r: number }[];
  crosses: { x: number; y: number }[];
  legend: { label: string; color: string }[];
  /** Layers that could not be parsed at all. */
  errors: Record<string, string>;
  /** Layers that parsed but draw nothing in the current window. */
  notices: Record<string, string>;
  xStep: number;
  yStep: number;
}

export const LAYER_COLORS = [
  "#4ed8c3",
  "#f0b24a",
  "#7aa8ff",
  "#ff8fab",
  "#a0e57b",
  "#c084fc",
  "#ff9f5a",
  "#5ad0ff"
];

export const THEME = {
  bg: "#070c14",
  grid: "rgba(125, 155, 195, 0.13)",
  gridMinor: "rgba(125, 155, 195, 0.055)",
  axis: "rgba(196, 214, 240, 0.6)",
  label: "#8b99b0",
  labelStrong: "#c8d6ea",
  cross: "#ff7a7a"
};

// ---------------------------------------------------------------------------
// Compiled expression cache
// ---------------------------------------------------------------------------

const compiledCache = new Map<string, (vars: Record<string, number>) => { re: number; im: number }>();

function getFn(expression: string, angleMode: AngleMode) {
  const key = `${angleMode}|${expression}`;
  const cached = compiledCache.get(key);
  if (cached) return cached;
  const fn = compile(expression, angleMode);
  if (compiledCache.size > 160) compiledCache.clear();
  compiledCache.set(key, fn);
  return fn;
}

function realValue(
  fn: (vars: Record<string, number>) => { re: number; im: number },
  vars: Record<string, number>
): number {
  try {
    const z = fn(vars);
    if (!Number.isFinite(z.re)) return NaN;
    if (Math.abs(z.im) > 1e-9) return NaN;
    return z.re;
  } catch {
    return NaN;
  }
}

function layerError(layer: GraphLayer, angleMode: AngleMode): string | null {
  try {
    getFn(layer.f, angleMode);
    if (layer.kind === "parametric") getFn(layer.g, angleMode);
    if (layer.kind === "implicit") getFn(layer.g || "0", angleMode);
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : "Invalid expression";
  }
}

// ---------------------------------------------------------------------------
// Sampling
// ---------------------------------------------------------------------------

function sampleFunctions(layer: GraphLayer, view: Viewport, angleMode: AngleMode, count = 1300): Polyline[] {
  const f = getFn(layer.f, angleMode);
  const span = view.xMax - view.xMin;
  const guard = Math.max(Math.abs(view.yMin), Math.abs(view.yMax), 1) * 1e5;

  // A continuous function cannot jump from above the window to below it between
  // two adjacent samples: that segment straddles a pole. Without this, tan(x)
  // and 1/x were joined by a false vertical line across the canvas.
  const top = Math.max(view.yMin, view.yMax);
  const bottom = Math.min(view.yMin, view.yMax);
  const isAsymptoteJump = (a: Pt, b: Pt): boolean =>
    (a.y > top && b.y < bottom) || (a.y < bottom && b.y > top);

  const build = (compute: (x: number) => number, color: string, dash: boolean): Polyline[] => {
    const sections: Polyline[] = [];
    let pts: Pt[] = [];
    const flush = () => {
      if (pts.length > 1) sections.push({ pts, color, width: dash ? 1.6 : 2.1, dash });
      pts = [];
    };
    for (let i = 0; i <= count; i++) {
      const x = view.xMin + (span * i) / count;
      const y = compute(x);
      if (!Number.isFinite(y) || Math.abs(y) > guard) {
        flush();
        continue;
      }
      if (pts.length > 0 && isAsymptoteJump(pts[pts.length - 1], { x, y })) flush();
      pts.push({ x, y });
    }
    flush();
    return sections;
  };

  const out = build((x) => realValue(f, { x }), layer.color, false);
  if (layer.derive === "derivative") {
    const h = Math.max(1e-9, Math.abs(span) * 1e-6);
    out.push(
      ...build(
        (x) => (realValue(f, { x: x + h }) - realValue(f, { x: x - h })) / (2 * h),
        lighten(layer.color),
        true
      )
    );
  }
  if (layer.derive === "integral") {
    const steps = 900;
    const dx = span / steps;
    let acc = 0;
    let prev = realValue(f, { x: view.xMin });
    const values: number[] = [];
    for (let i = 0; i <= steps; i++) {
      const x = view.xMin + i * dx;
      const y = realValue(f, { x });
      if (i > 0 && Number.isFinite(y) && Number.isFinite(prev)) {
        acc += ((prev + y) / 2) * dx;
      }
      values.push(Number.isFinite(y) ? acc : NaN);
      prev = y;
    }
    out.push(
      ...build(
        (x) => {
          const idx = Math.round(((x - view.xMin) / span) * steps);
          const v = values[Math.min(values.length - 1, Math.max(0, idx))];
          return Number.isFinite(v) ? v : NaN;
        },
        lighten(layer.color),
        true
      )
    );
  }
  return out;
}

function sampleParametric(layer: GraphLayer, angleMode: AngleMode, phase: number, count = 1500): Polyline[] {
  const fx = getFn(layer.f, angleMode);
  const fy = getFn(layer.g, angleMode);
  const from = layer.t0;
  const to = layer.t0 + (layer.t1 - layer.t0) * Math.min(1, Math.max(0, phase));
  const pts: Pt[] = [];
  for (let i = 0; i <= count; i++) {
    const t = from + ((to - from) * i) / count;
    const x = realValue(fx, { t, theta: t });
    const y = realValue(fy, { t, theta: t });
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    pts.push({ x, y });
  }
  return pts.length > 1 ? [{ pts, color: layer.color, width: 2.2, dash: false }] : [];
}

function samplePolar(layer: GraphLayer, angleMode: AngleMode, phase: number, count = 1400): Polyline[] {
  const fr = getFn(layer.f, angleMode);
  const from = layer.t0;
  const to = layer.t0 + (layer.t1 - layer.t0) * Math.min(1, Math.max(0, phase));
  const sections: Polyline[] = [];
  let pts: Pt[] = [];
  let lastAngle = from;
  const flush = () => {
    if (pts.length > 1) sections.push({ pts, color: layer.color, width: 2.2, dash: false });
    pts = [];
  };
  for (let i = 0; i <= count; i++) {
    const angle = from + ((to - from) * i) / count;
    const rad = angleMode === "deg" ? (angle * Math.PI) / 180 : angle;
    const r = realValue(fr, { theta: angle });
    if (!Number.isFinite(r)) {
      flush();
      lastAngle = angle;
      continue;
    }
    const x = r * Math.cos(rad);
    const y = r * Math.sin(rad);
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      flush();
      lastAngle = angle;
      continue;
    }
    // Long jumps between samples mean a pole; break the curve there.
    if (pts.length > 0) {
      const prev = pts[pts.length - 1];
      if (Math.hypot(x - prev.x, y - prev.y) > 1e6) flush();
    }
    pts.push({ x, y });
    lastAngle = angle;
  }
  void lastAngle;
  flush();
  return sections;
}

function sampleImplicit(layer: GraphLayer, view: Viewport, angleMode: AngleMode, res = 150): Polyline[] {
  const F = getFn(layer.f, angleMode);
  const target = realValue(getFn(layer.g || "0", angleMode), {});
  if (!Number.isFinite(target)) return [];
  const nx = res;
  const ny = res;
  const values: number[][] = [];
  for (let j = 0; j <= ny; j++) {
    const row: number[] = [];
    const y = view.yMin + ((view.yMax - view.yMin) * j) / ny;
    for (let i = 0; i <= nx; i++) {
      const x = view.xMin + ((view.xMax - view.xMin) * i) / nx;
      const v = realValue(F, { x, y });
      row.push(Number.isFinite(v) ? v - target : NaN);
    }
    values.push(row);
  }

  const out: Polyline[] = [];
  const px = (i: number) => view.xMin + ((view.xMax - view.xMin) * i) / nx;
  const py = (j: number) => view.yMin + ((view.yMax - view.yMin) * j) / ny;

  for (let j = 0; j < ny; j++) {
    for (let i = 0; i < nx; i++) {
      const v00 = values[j][i];
      const v10 = values[j][i + 1];
      const v11 = values[j + 1][i + 1];
      const v01 = values[j + 1][i];
      if ([v00, v10, v11, v01].some((v) => Number.isNaN(v))) continue;
      const corners = [
        { v: v00, p: { x: px(i), y: py(j) } },
        { v: v10, p: { x: px(i + 1), y: py(j) } },
        { v: v11, p: { x: px(i + 1), y: py(j + 1) } },
        { v: v01, p: { x: px(i), y: py(j + 1) } }
      ];
      const crossings: Pt[] = [];
      for (let k = 0; k < 4; k++) {
        const a = corners[k];
        const b = corners[(k + 1) % 4];
        if (Math.sign(a.v) !== Math.sign(b.v) && a.v !== 0 && b.v !== 0) {
          const t = a.v / (a.v - b.v);
          crossings.push({ x: a.p.x + (b.p.x - a.p.x) * t, y: a.p.y + (b.p.y - a.p.y) * t });
        } else if (a.v === 0) {
          crossings.push(a.p);
        }
      }
      for (let k = 0; k + 1 < crossings.length; k += 2) {
        out.push({ pts: [crossings[k], crossings[k + 1]], color: layer.color, width: 2, dash: false });
      }
    }
  }
  return out;
}

export interface ScatterPoint {
  x: number;
  y: number;
}

export function parseScatter(text: string): ScatterPoint[] {
  const points: ScatterPoint[] = [];
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith("#")) continue;
    const parts = line.split(/[,;\t ]+/).filter(Boolean);
    if (parts.length < 2) continue;
    const x = Number(parts[0]);
    const y = Number(parts[1]);
    if (Number.isFinite(x) && Number.isFinite(y)) points.push({ x, y });
  }
  return points;
}

// ---------------------------------------------------------------------------
// Ticks and scene
// ---------------------------------------------------------------------------

function niceStep(span: number, target: number): number {
  const raw = Math.abs(span) / Math.max(1, target);
  if (!Number.isFinite(raw) || raw === 0) return 1;
  const magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
  const normalised = raw / magnitude;
  const factor = normalised <= 1 ? 1 : normalised <= 2 ? 2 : normalised <= 5 ? 5 : 10;
  return factor * magnitude;
}

function tickLabel(value: number, step: number): string {
  if (value === 0) return "0";
  const magnitude = Math.abs(value);
  if (magnitude >= 1e6 || magnitude < 1e-4) {
    return value.toExponential(1).replace("e+", "e");
  }
  const decimals = Math.max(0, Math.min(8, -Math.floor(Math.log10(step)) + 1));
  const rounded = Number(value.toFixed(decimals));
  return String(rounded);
}

function lighten(hex: string): string {
  const value = hex.replace("#", "");
  const num = parseInt(value.length === 3 ? value.split("").map((c) => c + c).join("") : value, 16);
  const r = Math.min(255, ((num >> 16) & 255) + 55);
  const g = Math.min(255, ((num >> 8) & 255) + 55);
  const b = Math.min(255, (num & 255) + 55);
  return `rgb(${r}, ${g}, ${b})`;
}

export function buildScene(
  view: Viewport,
  size: Size,
  layers: GraphLayer[],
  options: SceneOptions,
  angleMode: AngleMode,
  phase = 1,
  intersections: Pt[] = []
): Scene {
  const width = Math.max(120, size.width);
  const height = Math.max(120, size.height);
  const xStep = niceStep(view.xMax - view.xMin, Math.round(width / 88));
  const yStep = niceStep(view.yMax - view.yMin, Math.round(height / 62));
  const sx = (x: number) => ((x - view.xMin) / (view.xMax - view.xMin)) * width;
  const sy = (y: number) => height - ((y - view.yMin) / (view.yMax - view.yMin)) * height;

  const gridLines: Scene["gridLines"] = [];
  const labels: Scene["labels"] = [];
  const errors: Record<string, string> = {};
  const notices: Record<string, string> = {};

  if (options.grid || options.labels) {
    const x0 = Math.ceil(view.xMin / xStep) * xStep;
    for (let x = x0; x <= view.xMax + xStep * 1e-9; x += xStep) {
      const px = sx(x);
      if (options.grid) gridLines.push({ x1: px, y1: 0, x2: px, y2: height, major: true });
      if (options.minorGrid && options.grid) {
        const minor = xStep / 5;
        for (let k = 1; k < 5; k++) {
          const mx = sx(x + minor * k);
          if (mx <= width) gridLines.push({ x1: mx, y1: 0, x2: mx, y2: height, major: false });
        }
      }
      if (options.labels && Math.abs(x) > xStep * 1e-6) {
        const axisY = Math.min(height - 2, Math.max(14, sy(0)));
        // Keep edge labels inside the canvas instead of clipping them.
        const align: "left" | "center" | "right" = px < 16 ? "left" : px > width - 16 ? "right" : "center";
        labels.push({
          x: px < 16 ? 3 : px > width - 16 ? width - 3 : px,
          y: axisY + (sy(0) > height - 20 ? -6 : 14),
          text: tickLabel(x, xStep),
          align,
          baseline: "middle"
        });
      }
    }
    const y0 = Math.ceil(view.yMin / yStep) * yStep;
    for (let y = y0; y <= view.yMax + yStep * 1e-9; y += yStep) {
      const py = sy(y);
      if (options.grid) gridLines.push({ x1: 0, y1: py, x2: width, y2: py, major: true });
      if (options.minorGrid && options.grid) {
        const minor = yStep / 5;
        for (let k = 1; k < 5; k++) {
          const my = sy(y + minor * k);
          if (my >= 0) gridLines.push({ x1: 0, y1: my, x2: width, y2: my, major: false });
        }
      }
      if (options.labels && Math.abs(y) > yStep * 1e-6) {
        const axisX = Math.min(width - 4, Math.max(38, sx(0)));
        labels.push({
          x: axisX - 6,
          y: Math.min(height - 8, Math.max(9, py)),
          text: tickLabel(y, yStep),
          align: "right",
          baseline: "middle"
        });
      }
    }
  }

  const axes: Scene["axes"] = [];
  if (view.yMin <= 0 && view.yMax >= 0) axes.push({ x1: 0, y1: sy(0), x2: width, y2: sy(0) });
  if (view.xMin <= 0 && view.xMax >= 0) axes.push({ x1: sx(0), y1: 0, x2: sx(0), y2: height });

  const paths: Scene["paths"] = [];
  const dots: Scene["dots"] = [];
  const legend: Scene["legend"] = [];

  const clip = (value: number) => Math.max(-1e6, Math.min(1e6, value));
  const toD = (sections: Polyline[]): string => {
    let d = "";
    for (const section of sections) {
      section.pts.forEach((p, idx) => {
        d += `${idx === 0 ? "M" : "L"}${clip(sx(p.x)).toFixed(2)} ${clip(sy(p.y)).toFixed(2)}`;
      });
    }
    return d;
  };

  for (const layer of layers) {
    if (!layer.visible) continue;
    const error = layerError(layer, angleMode);
    if (error) {
      errors[layer.id] = error;
      continue;
    }
    if (layer.kind === "points") {
      const points = parseScatter(layer.data);
      for (const p of points) dots.push({ x: sx(p.x), y: sy(p.y), color: layer.color, r: 3.4 });
      if (points.length) legend.push({ label: layer.f || "points", color: layer.color });
      continue;
    }
    const sections =
      layer.kind === "function"
        ? sampleFunctions(layer, view, angleMode)
        : layer.kind === "parametric"
          ? sampleParametric(layer, angleMode, phase)
          : layer.kind === "polar"
            ? samplePolar(layer, angleMode, phase)
            : sampleImplicit(layer, view, angleMode);

    if (sections.length === 0) {
      // Not a parse error: the curve is valid but lies outside the window.
      notices[layer.id] = `${layer.f} has no drawable points in this window.`;
      continue;
    }
    for (const section of sections) {
      paths.push({
        d: toD([section]),
        color: section.color,
        width: section.width,
        dash: section.dash
      });
    }
    const base = layer.kind === "function" ? layer.f : layer.kind === "parametric" ? `${layer.f}, ${layer.g}` : layer.f;
    legend.push({ label: base, color: layer.color });
    if (layer.derive !== "none") {
      legend.push({ label: `${layer.derive === "derivative" ? "d/dx" : "∫"} ${base}`, color: lighten(layer.color) });
    }
  }

  return {
    width,
    height,
    view,
    background: THEME.bg,
    gridLines: options.gridStyle === "dots" ? [] : gridLines,
    axes,
    labels,
    paths,
    dots,
    crosses: intersections.map((p) => ({ x: sx(p.x), y: sy(p.y) })),
    legend,
    errors,
    notices,
    xStep,
    yStep
  };
}

// ---------------------------------------------------------------------------
// Intersections
// ---------------------------------------------------------------------------

export function findIntersections(
  layers: GraphLayer[],
  view: Viewport,
  angleMode: AngleMode
): Pt[] {
  const funcs = layers.filter((l) => l.visible && l.kind === "function");
  const out: Pt[] = [];
  if (funcs.length < 2) return out;
  const span = view.xMax - view.xMin;
  const samples = 1600;

  for (let a = 0; a < funcs.length; a++) {
    for (let b = a + 1; b < funcs.length; b++) {
      let fa: (vars: Record<string, number>) => { re: number; im: number };
      let fb: (vars: Record<string, number>) => { re: number; im: number };
      try {
        fa = getFn(funcs[a].f, angleMode);
        fb = getFn(funcs[b].f, angleMode);
      } catch {
        continue;
      }
      const diff = (x: number) => {
        const ya = realValue(fa, { x });
        const yb = realValue(fb, { x });
        return Number.isFinite(ya) && Number.isFinite(yb) ? ya - yb : NaN;
      };
      let prevX = view.xMin;
      let prev = diff(prevX);
      for (let i = 1; i <= samples; i++) {
        const x = view.xMin + (span * i) / samples;
        const value = diff(x);
        if (Number.isFinite(prev) && Number.isFinite(value) && prev * value <= 0) {
          let lo = prevX;
          let hi = x;
          for (let k = 0; k < 70; k++) {
            const mid = (lo + hi) / 2;
            const vm = diff(mid);
            if (!Number.isFinite(vm)) break;
            if ((diff(lo) <= 0 && vm >= 0) || (diff(lo) >= 0 && vm <= 0)) hi = mid;
            else lo = mid;
          }
          const root = (lo + hi) / 2;
          const y = realValue(fa, { x: root });
          if (Number.isFinite(y)) {
            const duplicate = out.some(
              (p) => Math.abs(p.x - root) < span * 1e-4 && Math.abs(p.y - y) < span * 1e-4
            );
            if (!duplicate) out.push({ x: root, y });
          }
        }
        prevX = x;
        prev = value;
      }
    }
  }
  return out.slice(0, 80);
}

// ---------------------------------------------------------------------------
// Canvas renderer
// ---------------------------------------------------------------------------

export function drawScene(ctx: CanvasRenderingContext2D, scene: Scene): void {
  ctx.save();
  ctx.fillStyle = scene.background;
  ctx.fillRect(0, 0, scene.width, scene.height);

  ctx.lineWidth = 1;
  for (const line of scene.gridLines) {
    ctx.strokeStyle = line.major ? THEME.grid : THEME.gridMinor;
    ctx.beginPath();
    ctx.moveTo(line.x1 + 0.5, line.y1 + 0.5);
    ctx.lineTo(line.x2 + 0.5, line.y2 + 0.5);
    ctx.stroke();
  }

  ctx.strokeStyle = THEME.axis;
  ctx.lineWidth = 1.2;
  for (const axis of scene.axes) {
    ctx.beginPath();
    ctx.moveTo(axis.x1 + 0.5, axis.y1 + 0.5);
    ctx.lineTo(axis.x2 + 0.5, axis.y2 + 0.5);
    ctx.stroke();
  }

  ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
  ctx.fillStyle = THEME.label;
  for (const label of scene.labels) {
    ctx.textAlign = label.align;
    ctx.textBaseline = label.baseline;
    ctx.fillText(label.text, label.x, label.y);
  }

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, scene.width, scene.height);
  ctx.clip();
  for (const path of scene.paths) {
    if (!path.d) continue;
    const p = new Path2D(path.d);
    ctx.strokeStyle = path.color;
    ctx.lineWidth = path.width;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.setLineDash(path.dash ? [5, 4] : []);
    ctx.stroke(p);
  }
  ctx.setLineDash([]);

  for (const dot of scene.dots) {
    ctx.beginPath();
    ctx.fillStyle = dot.color;
    ctx.arc(dot.x, dot.y, dot.r, 0, Math.PI * 2);
    ctx.fill();
  }

  for (const cross of scene.crosses) {
    ctx.strokeStyle = THEME.cross;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.arc(cross.x, cross.y, 5.5, 0, Math.PI * 2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(cross.x - 2.5, cross.y);
    ctx.lineTo(cross.x + 2.5, cross.y);
    ctx.moveTo(cross.x, cross.y - 2.5);
    ctx.lineTo(cross.x, cross.y + 2.5);
    ctx.stroke();
  }
  ctx.restore();

  // Axis name hints.
  ctx.fillStyle = THEME.label;
  ctx.font = "italic 12px ui-monospace, monospace";
  ctx.textAlign = "right";
  ctx.textBaseline = "bottom";
  ctx.fillText("x", scene.width - 8, Math.min(scene.height - 8, Math.max(20, scene.height * 0.5) + (0)));
  ctx.fillText("y", 22, 18);
  ctx.restore();
}

// ---------------------------------------------------------------------------
// SVG renderer
// ---------------------------------------------------------------------------

const esc = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

export function sceneToSvg(scene: Scene, title = "CalcMaster Pro graph"): string {
  const parts: string[] = [];
  parts.push(
    `<svg xmlns="http://www.w3.org/2000/svg" width="${scene.width}" height="${scene.height}" ` +
      `viewBox="0 0 ${scene.width} ${scene.height}" role="img">`
  );
  parts.push(`<title>${esc(title)}</title>`);
  parts.push(`<rect width="${scene.width}" height="${scene.height}" fill="${THEME.bg}"/>`);
  for (const line of scene.gridLines) {
    parts.push(
      `<line x1="${line.x1.toFixed(2)}" y1="${line.y1.toFixed(2)}" x2="${line.x2.toFixed(2)}" ` +
        `y2="${line.y2.toFixed(2)}" stroke="${line.major ? THEME.grid : THEME.gridMinor}" stroke-width="1"/>`
    );
  }
  for (const axis of scene.axes) {
    parts.push(
      `<line x1="${axis.x1.toFixed(2)}" y1="${axis.y1.toFixed(2)}" x2="${axis.x2.toFixed(2)}" ` +
        `y2="${axis.y2.toFixed(2)}" stroke="${THEME.axis}" stroke-width="1.2"/>`
    );
  }
  for (const label of scene.labels) {
    const anchor = label.align === "center" ? "middle" : label.align === "right" ? "end" : "start";
    parts.push(
      `<text x="${label.x.toFixed(2)}" y="${label.y.toFixed(2)}" fill="${THEME.label}" ` +
        `font-family="ui-monospace, Menlo, monospace" font-size="11" text-anchor="${anchor}">${esc(label.text)}</text>`
    );
  }
  parts.push(`<defs><clipPath id="plot"><rect width="${scene.width}" height="${scene.height}"/></clipPath></defs>`);
  parts.push(`<g clip-path="url(#plot)">`);
  for (const path of scene.paths) {
    if (!path.d) continue;
    parts.push(
      `<path d="${path.d}" fill="none" stroke="${path.color}" stroke-width="${path.width}" ` +
        `${path.dash ? 'stroke-dasharray="5 4" ' : ""}stroke-linecap="round" stroke-linejoin="round"/>`
    );
  }
  for (const dot of scene.dots) {
    parts.push(
      `<circle cx="${dot.x.toFixed(2)}" cy="${dot.y.toFixed(2)}" r="${dot.r}" fill="${dot.color}"/>`
    );
  }
  for (const cross of scene.crosses) {
    parts.push(
      `<circle cx="${cross.x.toFixed(2)}" cy="${cross.y.toFixed(2)}" r="5.5" fill="none" ` +
        `stroke="${THEME.cross}" stroke-width="1.6"/>`
    );
  }
  parts.push(`</g>`);
  parts.push(`</svg>`);
  return parts.join("\n");
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

export function renderSceneToCanvas(scene: Scene, scale = 2): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(scene.width * scale);
  canvas.height = Math.round(scene.height * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas 2D is unavailable");
  ctx.scale(scale, scale);
  drawScene(ctx, scene);
  return canvas;
}

export async function exportScenePng(scene: Scene, filename = "calcmaster-graph.png"): Promise<string> {
  const canvas = renderSceneToCanvas(scene, 2);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("PNG encoding failed");
  return saveFile(filename, blob);
}

export async function exportSceneSvg(scene: Scene, filename = "calcmaster-graph.svg"): Promise<string> {
  return saveFile(filename, sceneToSvg(scene));
}

export async function exportScenePdf(scene: Scene, filename = "calcmaster-graph.pdf"): Promise<string> {
  const canvas = renderSceneToCanvas(scene, 2);
  const jpeg = await canvasToJpeg(canvas);
  const blob = await buildPdf(jpeg, canvas.width, canvas.height);
  return saveFile(filename, blob);
}

export const kindLabel = (kind: LayerKind): string =>
  kind === "function"
    ? "y = f(x)"
    : kind === "parametric"
      ? "parametric"
      : kind === "polar"
        ? "polar"
        : kind === "implicit"
          ? "implicit"
          : "scatter";
