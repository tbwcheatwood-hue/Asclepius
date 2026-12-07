// Shared symbol table and named workspaces.
//
// Every panel evaluates against this store by default: `expr.evaluate` merges
// the variables and user functions below into each evaluation, so `k = 5`
// typed in the calculator is available in graphs, calculus and the notebook.

import type { AngleMode } from "./expr";
import type { HistoryEntry } from "./history";

export type PrecisionMode = "f64" | "high";

export interface UserFunction {
  name: string;
  params: string[];
  body: string;
}

export interface WorkspaceState {
  version: 2;
  name: string;
  angleMode: AngleMode;
  precision: PrecisionMode;
  variables: Record<string, number>;
  functions: UserFunction[];
}

export interface Graph2DState {
  layers: unknown[];
  view: { xMin: number; xMax: number; yMin: number; yMax: number };
  options: { grid: boolean; labels: boolean; minorGrid: boolean; gridStyle: "lines" | "dots" };
}

export interface Graph3DState {
  expr: string;
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
  resolution: number;
  yaw: number;
  pitch: number;
  zoom: number;
  wireframe: boolean;
}

export interface NotebookCell {
  id: string;
  source: string;
}

export interface MatrixState {
  dim: number;
  a: string[][];
  b: string[][];
}

export interface WorkspaceDocument {
  version: 2;
  savedAt: string;
  workspace: WorkspaceState;
  history: HistoryEntry[];
  graph2d: Record<string, unknown> | null;
  graph3d: Record<string, unknown> | null;
  notebook: { cells: NotebookCell[] };
  matrix: Record<string, unknown> | null;
}

/** Notebook panel storage: exported workspaces carry the sheet's lines. */
export const NOTEBOOK_STORAGE_KEY = "calcmaster.notebook.cells.v1";

const KEY = "calcmaster.workspace.v2";
const MAX_VARIABLES = 200;
const MAX_FUNCTIONS = 50;
const MAX_SOURCE_LENGTH = 600;
const MAX_PARAMS = 4;
const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;

/** Names that would shadow a constant or a built-in function. */
const RESERVED = new Set([
  "pi", "PI", "e", "tau", "phi", "inf", "Infinity", "ans",
  "sin", "cos", "tan", "asin", "acos", "atan", "sinh", "cosh", "tanh",
  "asinh", "acosh", "atanh", "ln", "log", "log10", "lg", "log2", "exp",
  "sqrt", "cbrt", "abs", "arg", "conj", "re", "im", "floor", "ceil",
  "round", "sign", "deg", "rad", "gamma", "fact", "erf", "logb", "root",
  "mod", "gcd", "lcm", "ncr", "nCr", "npr", "nPr", "atan2", "hypot",
  "min", "max"
]);

export function isReservedName(name: string): boolean {
  return RESERVED.has(name) || RESERVED.has(name.toLowerCase());
}

function emptyWorkspace(): WorkspaceState {
  return {
    version: 2,
    name: "Untitled workspace",
    angleMode: "rad",
    precision: "f64",
    variables: {},
    functions: []
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function sanitizeVariableName(name: string): string | null {
  if (!IDENT.test(name) || isReservedName(name)) return null;
  return name;
}

/** Rebuilds a trusted state from untrusted JSON, dropping anything malformed. */
export function sanitizeWorkspace(raw: unknown): WorkspaceState {
  const base = emptyWorkspace();
  if (!isRecord(raw)) return base;

  const angleMode = raw.angleMode === "deg" || raw.angleMode === "grad" ? raw.angleMode : base.angleMode;
  const precision = raw.precision === "high" ? "high" : "f64";
  const name = typeof raw.name === "string" && raw.name.trim() ? raw.name.slice(0, 80) : base.name;

  const variables: Record<string, number> = {};
  if (isRecord(raw.variables)) {
    for (const [key, value] of Object.entries(raw.variables)) {
      const safe = sanitizeVariableName(key);
      if (!safe || typeof value !== "number" || !Number.isFinite(value)) continue;
      if (Object.keys(variables).length >= MAX_VARIABLES) break;
      variables[safe] = value;
    }
  }

  const functions: UserFunction[] = [];
  if (Array.isArray(raw.functions)) {
    for (const candidate of raw.functions) {
      if (!isRecord(candidate)) continue;
      const fnName = typeof candidate.name === "string" ? candidate.name : "";
      const params = Array.isArray(candidate.params)
        ? candidate.params.filter((p): p is string => typeof p === "string")
        : [];
      const body = typeof candidate.body === "string" ? candidate.body.trim() : "";
      if (!IDENT.test(fnName) || isReservedName(fnName)) continue;
      if (params.length > MAX_PARAMS || params.some((p) => !IDENT.test(p))) continue;
      if (new Set(params).size !== params.length) continue;
      if (!body || body.length > MAX_SOURCE_LENGTH) continue;
      if (functions.some((f) => f.name === fnName)) continue;
      if (functions.length >= MAX_FUNCTIONS) break;
      functions.push({ name: fnName, params, body });
    }
  }

  return { version: 2, name, angleMode, precision, variables, functions };
}

function load(): WorkspaceState {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(KEY);
  } catch {
    return emptyWorkspace();
  }
  if (!raw) return emptyWorkspace();
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed)) return emptyWorkspace();
    // Version 1 had no workspace; only accept the current shape.
    return sanitizeWorkspace(parsed);
  } catch {
    try {
      localStorage.removeItem(KEY);
    } catch {
      // Storage is unavailable; the in-memory workspace still works.
    }
    return emptyWorkspace();
  }
}

let current: WorkspaceState = typeof localStorage === "undefined" ? emptyWorkspace() : load();
let revision = 0;
const listeners = new Set<() => void>();

function persist(): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(current));
  } catch {
    // Quota or disabled storage: keep the in-memory state, it is still usable.
  }
}

function emit(): void {
  revision += 1;
  persist();
  for (const listener of listeners) listener();
}

export function getWorkspace(): WorkspaceState {
  return current;
}

export function getWorkspaceRevision(): number {
  return revision;
}

export function subscribeWorkspace(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function patchWorkspace(patch: Partial<Omit<WorkspaceState, "version">>): void {
  current = sanitizeWorkspace({ ...current, ...patch });
  emit();
}

export function setVariable(name: string, value: number): boolean {
  const safe = sanitizeVariableName(name);
  if (!safe || !Number.isFinite(value)) return false;
  current = { ...current, variables: { ...current.variables, [safe]: value } };
  emit();
  return true;
}

export function removeVariable(name: string): void {
  if (!(name in current.variables)) return;
  const next = { ...current.variables };
  delete next[name];
  current = { ...current, variables: next };
  emit();
}

export function upsertFunction(fn: UserFunction): boolean {
  const candidate = sanitizeWorkspace({
    ...current,
    functions: [...current.functions.filter((f) => f.name !== fn.name), fn]
  }).functions.find((f) => f.name === fn.name);
  if (!candidate) return false;
  current = {
    ...current,
    functions: [...current.functions.filter((f) => f.name !== candidate.name), candidate]
  };
  emit();
  return true;
}

export function removeFunction(name: string): void {
  if (!current.functions.some((f) => f.name === name)) return;
  current = { ...current, functions: current.functions.filter((f) => f.name !== name) };
  emit();
}

export function resetWorkspace(): void {
  current = emptyWorkspace();
  emit();
}

/** Map of custom function name → parameter count, for the parser. */
export function functionArity(): Record<string, number> {
  const table: Record<string, number> = {};
  for (const fn of current.functions) table[fn.name] = fn.params.length;
  return table;
}

export type DefineResult =
  | { ok: true; kind: "variable" | "function"; name: string }
  | { ok: false; error: string };

/**
 * Interprets one notebook / calculator line as a definition:
 * `k = 5` binds a variable, `f(x) = x^2` defines a function.
 */
export function defineSymbol(source: string): DefineResult {
  const text = source.trim();
  if (!text) return { ok: false, error: "Nothing to define." };
  if (text.length > MAX_SOURCE_LENGTH) return { ok: false, error: "Definition is too long." };

  const fnMatch = /^([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*=\s*([\s\S]+)$/.exec(text);
  if (fnMatch) {
    const name = fnMatch[1];
    const params = fnMatch[2]
      .split(",")
      .map((p) => p.trim())
      .filter(Boolean);
    const body = fnMatch[3].trim();
    if (!IDENT.test(name) || isReservedName(name)) {
      return { ok: false, error: `"${name}" is a reserved name.` };
    }
    if (params.length === 0 || params.length > MAX_PARAMS) {
      return { ok: false, error: `Functions take 1–${MAX_PARAMS} parameters.` };
    }
    if (params.some((p) => !IDENT.test(p) || isReservedName(p))) {
      return { ok: false, error: "Parameter names must be plain identifiers." };
    }
    if (new Set(params).size !== params.length) {
      return { ok: false, error: "Duplicate parameter name." };
    }
    if (!body) return { ok: false, error: "Function body is empty." };
    return upsertFunction({ name, params, body })
      ? { ok: true, kind: "function", name }
      : { ok: false, error: "Could not store the function." };
  }

  const varMatch = /^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([\s\S]+)$/.exec(text);
  if (varMatch) {
    const name = varMatch[1];
    if (!IDENT.test(name) || isReservedName(name)) {
      return { ok: false, error: `"${name}" is a reserved name.` };
    }
    const body = varMatch[2].trim();
    if (!body) return { ok: false, error: "Right-hand side is empty." };
    return { ok: false, error: `Evaluate "${body}" in the calculator and use its value.` };
  }

  return { ok: false, error: "Use name = expression or f(x) = expression." };
}

export function emptyDocument(): WorkspaceDocument {
  return {
    version: 2,
    savedAt: new Date().toISOString(),
    workspace: current,
    history: [],
    graph2d: null,
    graph3d: null,
    notebook: { cells: [] },
    matrix: null
  };
}

/** Validates an imported `.calcmaster.json` payload. */
export function parseWorkspaceDocument(raw: unknown): { ok: true; document: WorkspaceDocument } | { ok: false; error: string } {
  if (!isRecord(raw)) return { ok: false, error: "That file is not a CalcMaster workspace." };
  if (raw.version !== 2) return { ok: false, error: "Unsupported workspace version." };
  if (!isRecord(raw.workspace)) return { ok: false, error: "The workspace section is missing." };

  const base = emptyDocument();
  const notebookRaw = isRecord(raw.notebook) ? raw.notebook.cells : null;
  const cells = Array.isArray(notebookRaw)
    ? notebookRaw
        .filter((cell): cell is Record<string, unknown> => isRecord(cell))
        .slice(0, 200)
        .map((cell, index) => ({
          id: typeof cell.id === "string" ? cell.id : `cell-${index}`,
          source: typeof cell.source === "string" ? cell.source.slice(0, 2000) : ""
        }))
    : [];

  return {
    ok: true,
    document: {
      ...base,
      savedAt: typeof raw.savedAt === "string" ? raw.savedAt : base.savedAt,
      workspace: sanitizeWorkspace(raw.workspace),
      history: Array.isArray(raw.history) ? (raw.history as HistoryEntry[]).slice(0, 200) : [],
      graph2d: isRecord(raw.graph2d) ? raw.graph2d : null,
      graph3d: isRecord(raw.graph3d) ? raw.graph3d : null,
      notebook: { cells },
      matrix: isRecord(raw.matrix) ? raw.matrix : null
    }
  };
}

export function applyWorkspaceDocument(document: WorkspaceDocument): void {
  current = sanitizeWorkspace(document.workspace);
  emit();
}
