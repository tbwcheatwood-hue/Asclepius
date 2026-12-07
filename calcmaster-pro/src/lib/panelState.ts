// Persisted panel state.
//
// Workspace documents are built from these snapshots, which have to survive the
// panel being unmounted (the shell renders one tab at a time). Each panel loads
// its slice on mount, so an imported document appears the next time the tab
// opens, and saves its slice on every edit.

import type { SurfaceSettings } from "./graph3d";
import type { WorkspaceDocument } from "./workspace";

const KEY_2D = "calcmaster.graph2d.v1";
const KEY_3D = "calcmaster.graph3d.v1";
const KEY_MATRIX = "calcmaster.matrix.v1";

export interface StoredView {
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
}

export interface StoredGraphOptions {
  grid: boolean;
  labels: boolean;
  minorGrid: boolean;
  gridStyle: "lines" | "dots";
}

export interface StoredGraph2D {
  layers: unknown[];
  view: StoredView;
  options: StoredGraphOptions;
}

export interface StoredMatrix {
  dim: number;
  a: string[][];
  b: string[][];
}

function read(key: string): Record<string, unknown> | null {
  if (typeof localStorage === "undefined") return null;
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(key);
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

function write(key: string, value: unknown): void {
  if (typeof localStorage === "undefined") return;
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Storage quota or disabled storage: the panel keeps working in memory.
  }
}

const num = (value: unknown, fallback: number): number =>
  typeof value === "number" && Number.isFinite(value) ? value : fallback;

const bool = (value: unknown, fallback: boolean): boolean =>
  typeof value === "boolean" ? value : fallback;

export function loadGraph2D(): StoredGraph2D | null {
  const raw = read(KEY_2D);
  if (!raw) return null;
  if (!Array.isArray(raw.layers) || raw.layers.length === 0) return null;
  if (typeof raw.view !== "object" || raw.view === null) return null;
  const view = raw.view as Record<string, unknown>;
  const options = (typeof raw.options === "object" && raw.options !== null
    ? raw.options
    : {}) as Record<string, unknown>;
  const xMin = num(view.xMin, NaN);
  const xMax = num(view.xMax, NaN);
  const yMin = num(view.yMin, NaN);
  const yMax = num(view.yMax, NaN);
  if (![xMin, xMax, yMin, yMax].every(Number.isFinite) || xMin >= xMax || yMin >= yMax) return null;
  return {
    layers: raw.layers,
    view: { xMin, xMax, yMin, yMax },
    options: {
      grid: bool(options.grid, true),
      labels: bool(options.labels, true),
      minorGrid: bool(options.minorGrid, true),
      gridStyle: options.gridStyle === "dots" ? "dots" : "lines"
    }
  };
}

export function saveGraph2D(state: StoredGraph2D): void {
  write(KEY_2D, state);
}

const PROJECTIONS = new Set(["none", "contour"]);
const SLICES = new Set(["none", "x", "y", "z"]);

export function loadGraph3D(): Partial<SurfaceSettings> | null {
  const raw = read(KEY_3D);
  if (!raw) return null;
  const settings: Partial<SurfaceSettings> = {};
  if (typeof raw.expr === "string" && raw.expr.trim()) settings.expr = raw.expr.slice(0, 400);
  settings.xMin = num(raw.xMin, -5);
  settings.xMax = num(raw.xMax, 5);
  settings.yMin = num(raw.yMin, -5);
  settings.yMax = num(raw.yMax, 5);
  if (settings.xMin >= settings.xMax) settings.xMax = settings.xMin + 1;
  if (settings.yMin >= settings.yMax) settings.yMax = settings.yMin + 1;
  settings.resolution = Math.min(200, Math.max(8, Math.round(num(raw.resolution, 48))));
  settings.yaw = num(raw.yaw, -0.65);
  settings.pitch = num(raw.pitch, 0.52);
  settings.zoom = Math.min(8, Math.max(0.1, num(raw.zoom, 1)));
  settings.wireframe = bool(raw.wireframe, false);
  settings.projection = PROJECTIONS.has(String(raw.projection)) ? (raw.projection as "none" | "contour") : "none";
  settings.slice = SLICES.has(String(raw.slice)) ? (raw.slice as "none" | "x" | "y" | "z") : "none";
  settings.sliceAt = num(raw.sliceAt, 0);
  return settings;
}

export function saveGraph3D(settings: SurfaceSettings): void {
  write(KEY_3D, settings);
}

function matrixCells(value: unknown, size: number): string[][] | null {
  if (!Array.isArray(value) || value.length !== size) return null;
  const rows: string[][] = [];
  for (const row of value) {
    if (!Array.isArray(row) || row.length !== size) return null;
    rows.push(row.map((cell) => (typeof cell === "string" ? cell.slice(0, 40) : "")));
  }
  return rows;
}

export function loadMatrix(): StoredMatrix | null {
  const raw = read(KEY_MATRIX);
  if (!raw) return null;
  const dim = Math.round(num(raw.dim, 0));
  if (dim < 2 || dim > 5) return null;
  const a = matrixCells(raw.a, dim);
  const b = matrixCells(raw.b, dim);
  if (!a || !b) return null;
  return { dim, a, b };
}

export function saveMatrix(state: StoredMatrix): void {
  write(KEY_MATRIX, state);
}

export interface PanelStateSlices {
  graph2d: Record<string, unknown> | null;
  graph3d: Record<string, unknown> | null;
  matrix: Record<string, unknown> | null;
}

export function collectPanelState(): PanelStateSlices {
  const graph2d = loadGraph2D();
  const graph3d = loadGraph3D();
  const matrix = loadMatrix();
  return {
    graph2d: graph2d ? (graph2d as unknown as Record<string, unknown>) : null,
    graph3d: graph3d ? (graph3d as unknown as Record<string, unknown>) : null,
    matrix: matrix ? (matrix as unknown as Record<string, unknown>) : null
  };
}

/** Writes the graph and matrix slices of an imported document back to disk. */
export function applyPanelState(document: WorkspaceDocument): void {
  if (document.graph2d) write(KEY_2D, document.graph2d);
  if (document.graph3d) write(KEY_3D, document.graph3d);
  if (document.matrix) write(KEY_MATRIX, document.matrix);
}
