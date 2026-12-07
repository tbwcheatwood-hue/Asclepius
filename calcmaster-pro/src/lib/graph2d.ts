// 2D graphing geometry. Sampling, ticks and the drawing scene live here so the
// canvas renderer, the SVG exporter and the PDF exporter share one definition.

import { AngleMode, Parser, angleToRadians, compile } from "./expr";
import { SlopeSegment, slopeField as sampleSlopeField, solveRk4 } from "./ode";
import { buildPdf, canvasToJpeg } from "./pdf";
import { saveFile } from "./save";
import { getWorkspaceRevision } from "./workspace";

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

export type LayerKind =
  | "function"
  | "parametric"
  | "polar"
  | "implicit"
  | "points"
  | "inequality"
  | "slope";
export type Derived = "none" | "derivative" | "integral";

/** Free-parameter values supplied by the panel's sliders. */
export type ParamValues = Record<string, number>;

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
  /** slope: clicked initial conditions, each integrated in both directions. */
  solutions?: { x0: number; y0: number }[];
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

export type PoiKind = "root" | "extremum" | "intercept" | "intersection";

export interface Poi {
  kind: PoiKind;
  x: number;
  y: number;
  label: string;
  layer: string;
}

export interface PoiHit {
  poi: Poi;
  distance: number;
}

export interface Scene {
  width: number;
  height: number;
  view: Viewport;
  background: string;
  /** Shaded regions (inequalities), already in screen coordinates. */
  fills: { d: string; color: string; opacity: number }[];
  /** Points of interest, already in screen coordinates. */
  markers: { x: number; y: number; kind: PoiKind; label: string }[];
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
  // The workspace revision is part of the key: compile() snapshots the shared
  // variables, so editing k = 5 must not keep plotting the old constant.
  const key = `${getWorkspaceRevision()}|${angleMode}|${expression}`;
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
    if (layer.kind === "inequality") {
      const spec = parseInequality(layer.f);
      if (!spec) return "Write the region as y <= f(x), y >= f(x), y < f(x) or y > f(x).";
      getFn(spec.expression, angleMode);
      return null;
    }
    if (layer.kind === "implicit") {
      const split = splitEquation(layer.f);
      if (split) {
        getFn(`(${split.left}) - (${split.right})`, angleMode);
      } else {
        getFn(layer.f, angleMode);
        getFn(layer.g || "0", angleMode);
      }
      return null;
    }
    getFn(layer.f, angleMode);
    if (layer.kind === "parametric" || layer.kind === "slope") {
      if (layer.kind === "parametric") getFn(layer.g, angleMode);
    }
    return null;
  } catch (error) {
    return error instanceof Error ? error.message : "Invalid expression";
  }
}

/** `x^2 + y^2 = 16` → both sides, or null when there is no top-level `=`. */
export function splitEquation(text: string): { left: string; right: string } | null {
  const index = text.indexOf("=");
  if (index < 0) return null;
  const left = text.slice(0, index).trim();
  const right = text.slice(index + 1).trim();
  if (!left || !right) return null;
  return { left, right };
}

// ---------------------------------------------------------------------------
// Sampling
// ---------------------------------------------------------------------------

function sampleFunctions(
  layer: GraphLayer,
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues = {},
  count = 1300
): Polyline[] {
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

  const out = build((x) => realValue(f, { ...params, x }), layer.color, false);
  if (layer.derive === "derivative") {
    const h = Math.max(1e-9, Math.abs(span) * 1e-6);
    out.push(
      ...build(
        (x) =>
          (realValue(f, { ...params, x: x + h }) - realValue(f, { ...params, x: x - h })) / (2 * h),
        lighten(layer.color),
        true
      )
    );
  }
  if (layer.derive === "integral") {
    const steps = 900;
    const dx = span / steps;
    let acc = 0;
    let prev = realValue(f, { ...params, x: view.xMin });
    const values: number[] = [];
    for (let i = 0; i <= steps; i++) {
      const x = view.xMin + i * dx;
      const y = realValue(f, { ...params, x });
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

function sampleParametric(
  layer: GraphLayer,
  angleMode: AngleMode,
  phase: number,
  params: ParamValues = {},
  count = 1500
): Polyline[] {
  const fx = getFn(layer.f, angleMode);
  const fy = getFn(layer.g, angleMode);
  const from = layer.t0;
  const to = layer.t0 + (layer.t1 - layer.t0) * Math.min(1, Math.max(0, phase));
  const pts: Pt[] = [];
  for (let i = 0; i <= count; i++) {
    const t = from + ((to - from) * i) / count;
    const x = realValue(fx, { ...params, t, theta: t });
    const y = realValue(fy, { ...params, t, theta: t });
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    pts.push({ x, y });
  }
  return pts.length > 1 ? [{ pts, color: layer.color, width: 2.2, dash: false }] : [];
}

function samplePolar(
  layer: GraphLayer,
  angleMode: AngleMode,
  phase: number,
  params: ParamValues = {},
  count = 1400
): Polyline[] {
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
    const rad = angleToRadians(angle, angleMode);
    const r = realValue(fr, { ...params, theta: angle });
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

function sampleImplicit(
  layer: GraphLayer,
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues = {},
  res = 150
): Polyline[] {
  // Either one equation (`x^2 + y^2 = 16`) or an expression F and a target c.
  const split = splitEquation(layer.f);
  const F = split
    ? getFn(`(${split.left}) - (${split.right})`, angleMode)
    : getFn(layer.f, angleMode);
  const target = split ? 0 : realValue(getFn(layer.g || "0", angleMode), params);
  if (!Number.isFinite(target)) return [];
  const nx = res;
  const ny = res;
  const values: number[][] = [];
  for (let j = 0; j <= ny; j++) {
    const row: number[] = [];
    const y = view.yMin + ((view.yMax - view.yMin) * j) / ny;
    for (let i = 0; i <= nx; i++) {
      const x = view.xMin + ((view.xMax - view.xMin) * i) / nx;
      const v = realValue(F, { ...params, x, y });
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

// ---------------------------------------------------------------------------
// Inequalities
// ---------------------------------------------------------------------------

export interface InequalitySpec {
  relation: "<=" | ">=" | "<" | ">";
  expression: string;
}

/** Reads `y <= x^2` (and the other three relations) from a layer's text. */
export function parseInequality(text: string): InequalitySpec | null {
  const match = /^\s*y\s*(<=|>=|<|>)\s*([\s\S]+)$/.exec(text);
  if (!match) return null;
  const expression = match[2].trim();
  if (!expression) return null;
  return { relation: match[1] as InequalitySpec["relation"], expression };
}

/** Whether the point (y, rhs) satisfies the region's relation. */
export function inequalityHolds(spec: InequalitySpec, y: number, rhs: number): boolean {
  switch (spec.relation) {
    case "<=":
      return y <= rhs;
    case ">=":
      return y >= rhs;
    case "<":
      return y < rhs;
    default:
      return y > rhs;
  }
}

interface InequalitySampling {
  boundary: Polyline[];
  fill: { pts: Pt[]; below: boolean; strict: boolean } | null;
}

function sampleInequality(
  layer: GraphLayer,
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues,
  count = 900
): InequalitySampling {
  const spec = parseInequality(layer.f);
  if (!spec) return { boundary: [], fill: null };
  const fn = getFn(spec.expression, angleMode);
  const span = view.xMax - view.xMin;
  const guard = Math.max(Math.abs(view.yMin), Math.abs(view.yMax), 1) * 1e5;
  const pts: Pt[] = [];
  for (let i = 0; i <= count; i++) {
    const x = view.xMin + (span * i) / count;
    const y = realValue(fn, { ...params, x });
    if (!Number.isFinite(y) || Math.abs(y) > guard) {
      pts.push({ x, y: NaN });
      continue;
    }
    pts.push({ x, y });
  }

  // Split the boundary at undefined samples so a pole does not shade across
  // the whole window.
  const runs: Pt[][] = [];
  let run: Pt[] = [];
  for (const p of pts) {
    if (Number.isNaN(p.y)) {
      if (run.length > 1) runs.push(run);
      run = [];
      continue;
    }
    run.push(p);
  }
  if (run.length > 1) runs.push(run);

  const strict = spec.relation === "<" || spec.relation === ">";
  const below = spec.relation === "<=" || spec.relation === "<";
  const longest = runs.reduce<Pt[] | null>((best, r) => (!best || r.length > best.length ? r : best), null);
  return {
    boundary: runs.map((r) => ({ pts: r, color: layer.color, width: 2, dash: strict })),
    fill: longest ? { pts: longest, below, strict } : null
  };
}

// ---------------------------------------------------------------------------
// ODE slope fields
// ---------------------------------------------------------------------------

function slopeFunction(layer: GraphLayer, angleMode: AngleMode, params: ParamValues) {
  const fn = getFn(layer.f, angleMode);
  return (x: number, y: number) => realValue(fn, { ...params, x, y });
}

function sampleSlopeLayer(
  layer: GraphLayer,
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues,
  columns = 24,
  rows = 16
): { segments: SlopeSegment[]; skipped: number } {
  const field = sampleSlopeField(slopeFunction(layer, angleMode, params), view, columns, rows);
  return { segments: field.segments, skipped: field.skipped };
}

/** Integrates one initial condition forwards and backwards across the window. */
export function solutionCurvePoints(
  expression: string,
  view: Viewport,
  x0: number,
  y0: number,
  angleMode: AngleMode = "rad",
  params: ParamValues = {}
): Pt[] {
  const fn = getFn(expression, angleMode);
  const ode = (x: number, y: number) => realValue(fn, { ...params, x, y });
  const span = view.xMax - view.xMin;
  if (!(span > 0) || !Number.isFinite(span)) return [];
  const h = Math.max(1e-4, span / 600);
  const forward = solveRk4(ode, x0, y0, view.xMax, h);
  const backward = solveRk4(ode, x0, y0, view.xMin, h);
  const guard = Math.max(Math.abs(view.yMin), Math.abs(view.yMax), 1) * 1e5;
  const merge = [...backward.samples.slice(1).reverse(), ...forward.samples];
  const pts: Pt[] = [];
  for (const p of merge) {
    if (!Number.isFinite(p.x) || !Number.isFinite(p.y) || Math.abs(p.y) > guard) continue;
    pts.push(p);
  }
  return pts;
}

function sampleSolutions(
  layer: GraphLayer,
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues
): Polyline[] {
  const out: Polyline[] = [];
  for (const start of layer.solutions ?? []) {
    const pts = solutionCurvePoints(layer.f, view, start.x0, start.y0, angleMode, params);
    if (pts.length > 1) out.push({ pts, color: lighten(layer.color), width: 2.1, dash: false });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Parameters
// ---------------------------------------------------------------------------

export interface ParameterSpec {
  name: string;
  min: number;
  max: number;
  step: number;
  value: number;
}

const PARAM_EXCLUDED = new Set([
  "x",
  "y",
  "t",
  "theta",
  "pi",
  "PI",
  "e",
  "tau",
  "phi",
  "inf",
  "Infinity",
  "ans"
]);

function expressionsOf(layer: GraphLayer): string[] {
  switch (layer.kind) {
    case "function":
    case "polar":
    case "slope":
      return [layer.f];
    case "parametric":
      return [layer.f, layer.g];
    case "implicit": {
      const split = splitEquation(layer.f);
      return split ? [split.left, split.right] : [layer.f, layer.g];
    }
    case "inequality": {
      const spec = parseInequality(layer.f);
      return spec ? [spec.expression] : [];
    }
    default:
      return [];
  }
}

/** Free symbols in the visible expressions, ready for auto-generated sliders. */
export function detectParameters(layers: GraphLayer[]): ParameterSpec[] {
  const names = new Set<string>();
  for (const layer of layers) {
    if (!layer.visible) continue;
    for (const expression of expressionsOf(layer)) {
      if (!expression.trim()) continue;
      try {
        const parser = new Parser(expression);
        parser.parse();
        for (const name of parser.foundVariables) {
          if (!PARAM_EXCLUDED.has(name)) names.add(name);
        }
      } catch {
        // Half-typed input is normal while the user writes a layer; the other
        // layers' parameters should still appear.
        continue;
      }
    }
  }
  return [...names].sort().map((name) => ({ name, min: -5, max: 5, step: 0.1, value: 1 }));
}

// ---------------------------------------------------------------------------
// Points of interest
// ---------------------------------------------------------------------------

function bisect(fn: (x: number) => number, a: number, b: number, iterations = 60): number | null {
  let lo = a;
  let hi = b;
  let vlo = fn(lo);
  const vhi = fn(hi);
  if (!Number.isFinite(vlo) || !Number.isFinite(vhi) || vlo * vhi > 0) return null;
  for (let i = 0; i < iterations; i++) {
    const mid = (lo + hi) / 2;
    const vm = fn(mid);
    if (!Number.isFinite(vm)) return null;
    if (vlo * vm <= 0) {
      hi = mid;
    } else {
      lo = mid;
      vlo = vm;
    }
  }
  return (lo + hi) / 2;
}

/**
 * Roots, local extrema, y-intercepts and curve intersections inside the window.
 * Everything is sampled and refined here so the canvas can just draw markers.
 */
export function findPointsOfInterest(
  layers: GraphLayer[],
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues = {}
): Poi[] {
  const out: Poi[] = [];
  const span = view.xMax - view.xMin;
  const samples = 900;
  const inView = (p: Pt) =>
    p.x >= view.xMin && p.x <= view.xMax && p.y >= view.yMin && p.y <= view.yMax;
  const add = (poi: Poi) => {
    const duplicate = out.some(
      (p) => p.kind === poi.kind && Math.abs(p.x - poi.x) < span * 2e-4 && Math.abs(p.y - poi.y) < span * 2e-4
    );
    if (!duplicate && out.length < 160) out.push(poi);
  };

  for (const layer of layers) {
    if (!layer.visible || layer.kind !== "function" || !layer.f.trim()) continue;
    let fn: (vars: Record<string, number>) => { re: number; im: number };
    try {
      fn = getFn(layer.f, angleMode);
    } catch {
      continue;
    }
    const f = (x: number) => realValue(fn, { ...params, x });

    const yIntercept = f(0);
    if (Number.isFinite(yIntercept) && view.xMin <= 0 && view.xMax >= 0) {
      add({ kind: "intercept", x: 0, y: yIntercept, label: `y-intercept (0, ${yIntercept.toFixed(4)})`, layer: layer.f });
    }

    let prevX = view.xMin;
    let prev = f(prevX);
    const h = Math.max(1e-7, span * 1e-6);
    for (let i = 1; i <= samples; i++) {
      const x = view.xMin + (span * i) / samples;
      const value = f(x);
      if (Number.isFinite(prev) && Number.isFinite(value)) {
        if (prev === 0) {
          add({ kind: "root", x: prevX, y: 0, label: `root (${prevX.toFixed(4)}, 0)`, layer: layer.f });
        } else if (prev * value < 0) {
          const root = bisect(f, prevX, x);
          if (root !== null && Math.abs(f(root)) < Math.abs(span) * 1e-3) {
            add({ kind: "root", x: root, y: 0, label: `root (${root.toFixed(4)}, 0)`, layer: layer.f });
          }
        }
      }
      // Extrema: sign change of the central difference. A sample can land
      // exactly on the stationary point (f'(x) = 0), so that counts too.
      const slopePrev = (f(prevX + h) - f(prevX - h)) / (2 * h);
      const slopeNow = (f(x + h) - f(x - h)) / (2 * h);
      const crossed =
        Number.isFinite(slopePrev) &&
        Number.isFinite(slopeNow) &&
        ((slopePrev < 0 && slopeNow >= 0) || (slopePrev > 0 && slopeNow <= 0));
      if (crossed) {
        const extreme = bisect((t) => (f(t + h) - f(t - h)) / (2 * h), prevX, x, 60);
        if (extreme !== null) {
          const y = f(extreme);
          const curvature = (f(extreme + h) - 2 * y + f(extreme - h)) / (h * h);
          const point = { x: extreme, y };
          // Curvature zero means an inflection (x³ at 0), not an extremum.
          if (
            Number.isFinite(y) &&
            Number.isFinite(curvature) &&
            Math.abs(curvature) > 1e-9 * Math.max(1, Math.abs(y)) &&
            inView(point)
          ) {
            add({
              kind: "extremum",
              x: extreme,
              y,
              label: `${curvature > 0 ? "minimum" : "maximum"} (${extreme.toFixed(4)}, ${y.toFixed(4)})`,
              layer: layer.f
            });
          }
        }
      }
      prevX = x;
      prev = value;
    }
  }

  for (const p of findIntersections(layers, view, angleMode, params)) {
    add({
      kind: "intersection",
      x: p.x,
      y: p.y,
      label: `intersection (${p.x.toFixed(4)}, ${p.y.toFixed(4)})`,
      layer: "curves"
    });
  }

  return out;
}

/** Nearest marker within `tolerance` world units, or null. */
export function nearestPoi(
  points: Poi[],
  x: number,
  y: number,
  tolerance: number
): PoiHit | null {
  let best: PoiHit | null = null;
  for (const poi of points) {
    const distance = Math.hypot(poi.x - x, poi.y - y);
    if (distance <= tolerance && (!best || distance < best.distance)) {
      best = { poi, distance };
    }
  }
  return best;
}

// ---------------------------------------------------------------------------
// Sampling exports (CSV and tests)
// ---------------------------------------------------------------------------

/** Long-format sample table: one row per point, tagged with its layer. */
export function sceneToCsv(
  layers: GraphLayer[],
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues = {},
  samples = 240
): string {
  const rows: string[] = ["layer,kind,x,y"];
  const cell = (value: number) => (Number.isFinite(value) ? String(value) : "");
  // Expressions can contain commas (min(x, 1)), so quote the label column.
  const label = (text: string) => `"${text.replace(/"/g, '""')}"`;
  for (const layer of layers) {
    if (!layer.visible) continue;
    if (layer.kind === "function") {
      let fn;
      try {
        fn = getFn(layer.f, angleMode);
      } catch {
        continue;
      }
      for (let i = 0; i <= samples; i++) {
        const x = view.xMin + ((view.xMax - view.xMin) * i) / samples;
        rows.push(`${label(layer.f)},function,${cell(x)},${cell(realValue(fn, { ...params, x }))}`);
      }
    } else if (layer.kind === "parametric" || layer.kind === "polar") {
      let xFn;
      let yFn;
      try {
        if (layer.kind === "polar") {
          const fr = getFn(layer.f, angleMode);
          xFn = (t: number) => {
            const r = realValue(fr, { ...params, theta: t });
            return r * Math.cos(angleToRadians(t, angleMode));
          };
          yFn = (t: number) => {
            const r = realValue(fr, { ...params, theta: t });
            return r * Math.sin(angleToRadians(t, angleMode));
          };
        } else {
          const fx = getFn(layer.f, angleMode);
          const fy = getFn(layer.g, angleMode);
          xFn = (t: number) => realValue(fx, { ...params, t, theta: t });
          yFn = (t: number) => realValue(fy, { ...params, t, theta: t });
        }
      } catch {
        continue;
      }
      for (let i = 0; i <= samples; i++) {
        const t = layer.t0 + ((layer.t1 - layer.t0) * i) / samples;
        rows.push(`${label(layer.f)},${layer.kind},${cell(xFn(t))},${cell(yFn(t))}`);
      }
    }
  }
  return rows.join("\n");
}

export async function exportSceneCsv(
  layers: GraphLayer[],
  view: Viewport,
  angleMode: AngleMode,
  params: ParamValues = {},
  filename = "calcmaster-samples.csv"
): Promise<string> {
  return saveFile(filename, sceneToCsv(layers, view, angleMode, params));
}

/** Points on an implicit curve (used by the marching-squares tests). */
export function implicitCurvePoints(
  equation: string,
  view: Viewport,
  angleMode: AngleMode = "rad",
  res = 80,
  params: ParamValues = {}
): Pt[] {
  return sampleImplicit(
    {
      id: "test",
      kind: "implicit",
      color: "#000",
      visible: true,
      f: equation,
      g: "0",
      data: "",
      t0: 0,
      t1: 1,
      derive: "none"
    },
    view,
    angleMode,
    params,
    res
  ).flatMap((section) => section.pts);
}

/** Points on r = f(theta) (used by the polar tests). */
export function polarCurvePoints(
  expression: string,
  t0: number,
  t1: number,
  angleMode: AngleMode = "rad",
  count = 400
): Pt[] {
  const sections = samplePolar(
    {
      id: "test",
      kind: "polar",
      color: "#000",
      visible: true,
      f: expression,
      g: "",
      data: "",
      t0,
      t1,
      derive: "none"
    },
    angleMode,
    1,
    {},
    count
  );
  return sections.flatMap((section) => section.pts);
}

/** Points on (x(t), y(t)) (used by the parametric tests). */
export function parametricCurvePoints(
  fx: string,
  fy: string,
  t0: number,
  t1: number,
  angleMode: AngleMode = "rad",
  count = 400
): Pt[] {
  const sections = sampleParametric(
    {
      id: "test",
      kind: "parametric",
      color: "#000",
      visible: true,
      f: fx,
      g: fy,
      data: "",
      t0,
      t1,
      derive: "none"
    },
    angleMode,
    1,
    {},
    count
  );
  return sections.flatMap((section) => section.pts);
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
  intersections: Pt[] = [],
  extras: { params?: ParamValues; pois?: Poi[] } = {}
): Scene {
  const params = extras.params ?? {};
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
  const fills: Scene["fills"] = [];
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
    if (layer.kind === "inequality") {
      const sampling = sampleInequality(layer, view, angleMode, params);
      if (sampling.boundary.length === 0) {
        notices[layer.id] = `${layer.f} has no drawable boundary in this window.`;
        continue;
      }
      for (const section of sampling.boundary) {
        paths.push({
          d: toD([section]),
          color: section.color,
          width: section.width,
          dash: section.dash
        });
      }
      if (sampling.fill) {
        const pts = sampling.fill.pts;
        let d = "";
        pts.forEach((p, idx) => {
          d += `${idx === 0 ? "M" : "L"}${clip(sx(p.x)).toFixed(2)} ${clip(sy(p.y)).toFixed(2)}`;
        });
        const edgeY = sampling.fill.below ? height : 0;
        d += `L${clip(sx(pts[pts.length - 1].x)).toFixed(2)} ${edgeY}`;
        d += `L${clip(sx(pts[0].x)).toFixed(2)} ${edgeY}Z`;
        // Plain hex plus fill-opacity keeps the SVG export valid too.
        fills.push({ d, color: layer.color, opacity: 0.16 });
      }
      legend.push({ label: layer.f, color: layer.color });
      continue;
    }

    if (layer.kind === "slope") {
      const field = sampleSlopeLayer(layer, view, angleMode, params);
      for (const segment of field.segments) {
        const cx = sx(segment.x);
        const cy = sy(segment.y);
        const len = 5;
        const dx = segment.px * len;
        const dy = segment.py * len;
        paths.push({
          d: `M${(cx - dx).toFixed(2)} ${(cy - dy).toFixed(2)}L${(cx + dx).toFixed(2)} ${(cy + dy).toFixed(2)}`,
          color: layer.color,
          width: 1,
          dash: false
        });
      }
      const curves = sampleSolutions(layer, view, angleMode, params);
      for (const curve of curves) {
        paths.push({ d: toD([curve]), color: curve.color, width: curve.width, dash: curve.dash });
      }
      if (field.segments.length === 0 && curves.length === 0) {
        notices[layer.id] = `y' = ${layer.f} has no finite slopes in this window.`;
        continue;
      }
      legend.push({ label: `y' = ${layer.f}`, color: layer.color });
      if (curves.length > 0) {
        legend.push({ label: `${curves.length} solution curve${curves.length === 1 ? "" : "s"}`, color: lighten(layer.color) });
      }
      continue;
    }

    const sections =
      layer.kind === "function"
        ? sampleFunctions(layer, view, angleMode, params)
        : layer.kind === "parametric"
          ? sampleParametric(layer, angleMode, phase, params)
          : layer.kind === "polar"
            ? samplePolar(layer, angleMode, phase, params)
            : sampleImplicit(layer, view, angleMode, params);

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
    fills,
    markers: (extras.pois ?? []).map((poi) => ({
      x: sx(poi.x),
      y: sy(poi.y),
      kind: poi.kind,
      label: poi.label
    })),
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
  angleMode: AngleMode,
  params: ParamValues = {}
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
        const ya = realValue(fa, { ...params, x });
        const yb = realValue(fb, { ...params, x });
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
          const y = realValue(fa, { ...params, x: root });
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

export function drawScene(
  ctx: CanvasRenderingContext2D,
  scene: Scene,
  options: { transparent?: boolean } = {}
): void {
  ctx.save();
  if (!options.transparent) {
    ctx.fillStyle = scene.background;
    ctx.fillRect(0, 0, scene.width, scene.height);
  }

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
  for (const fill of scene.fills) {
    if (!fill.d) continue;
    ctx.save();
    ctx.globalAlpha = fill.opacity;
    ctx.fillStyle = fill.color;
    ctx.fill(new Path2D(fill.d));
    ctx.restore();
  }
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

  for (const marker of scene.markers) {
    ctx.fillStyle = THEME.labelStrong;
    ctx.strokeStyle = THEME.bg;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    if (marker.kind === "extremum") {
      ctx.rect(marker.x - 3.4, marker.y - 3.4, 6.8, 6.8);
    } else if (marker.kind === "intercept") {
      ctx.moveTo(marker.x, marker.y - 4.6);
      ctx.lineTo(marker.x + 4.2, marker.y + 3.2);
      ctx.lineTo(marker.x - 4.2, marker.y + 3.2);
      ctx.closePath();
    } else {
      ctx.arc(marker.x, marker.y, 3.6, 0, Math.PI * 2);
    }
    ctx.fill();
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
  for (const fill of scene.fills) {
    if (!fill.d) continue;
    parts.push(
      `<path d="${fill.d}" fill="${fill.color}" fill-opacity="${fill.opacity}" stroke="none"/>`
    );
  }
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
  for (const marker of scene.markers) {
    parts.push(
      `<circle cx="${marker.x.toFixed(2)}" cy="${marker.y.toFixed(2)}" r="3.6" fill="${THEME.labelStrong}" ` +
        `stroke="${THEME.bg}" stroke-width="1.4"/>`
    );
  }
  parts.push(`</g>`);
  parts.push(`</svg>`);
  return parts.join("\n");
}

// ---------------------------------------------------------------------------
// Export
// ---------------------------------------------------------------------------

export function renderSceneToCanvas(
  scene: Scene,
  scale = 2,
  options: { transparent?: boolean } = {}
): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(scene.width * scale);
  canvas.height = Math.round(scene.height * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas 2D is unavailable");
  ctx.scale(scale, scale);
  drawScene(ctx, scene, options);
  return canvas;
}

export async function exportScenePng(
  scene: Scene,
  filename = "calcmaster-graph.png",
  options: { transparent?: boolean } = {}
): Promise<string> {
  const canvas = renderSceneToCanvas(scene, 2, options);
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

export const kindLabel = (kind: LayerKind): string => {
  switch (kind) {
    case "function":
      return "y = f(x)";
    case "parametric":
      return "parametric";
    case "polar":
      return "polar";
    case "implicit":
      return "implicit";
    case "inequality":
      return "inequality";
    case "slope":
      return "slope field";
    default:
      return "scatter";
  }
};
