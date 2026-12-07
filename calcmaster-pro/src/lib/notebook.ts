// Pure evaluation engine for the notebook sheet.
//
// Each line is either an expression, a variable definition (`k = 5`) or a
// function definition (`f(x) = x^3`). Lines run top to bottom against a copy of
// the shared workspace, so editing an upstream line recomputes everything below
// it, and references (`#2`, `ans`) always resolve to the values on screen.

import { compileUserFunctions, evaluate } from "./expr";
import { formatComplex, formatNumber } from "./format";
import { isReservedName, type UserFunction, type WorkspaceState } from "./workspace";

export const MAX_NOTEBOOK_CELLS = 200;
export const MAX_NOTEBOOK_SOURCE = 2000;
const MAX_PARAMS = 4;
const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;

export interface NotebookCell {
  id: string;
  source: string;
}

export type LineKind = "empty" | "definition" | "expression" | "error";

export interface NotebookLineResult {
  id: string;
  /** 1-based line number, the one `#n` refers to. */
  index: number;
  source: string;
  /** Source with `#n` / `ans` substituted, for display and debugging. */
  resolved: string;
  kind: LineKind;
  /** Display text: the formatted value, a definition note or the error. */
  text: string;
  /** Numeric value when the line produced a real number (definitions included). */
  numeric: number | null;
  error?: string;
  warnings: string[];
}

export interface NotebookRun {
  lines: NotebookLineResult[];
  /** Variables this sheet defines (already merged into downstream evaluation). */
  variables: Record<string, number>;
  /** Functions this sheet defines, in order. */
  functions: UserFunction[];
  /** True when the sheet has more lines than the cap and was truncated. */
  capped: boolean;
}

export type LineClassification =
  | { kind: "empty" }
  | { kind: "function"; name: string; params: string[]; body: string }
  | { kind: "variable"; name: string; expr: string }
  | { kind: "expression"; expr: string };

const FUNCTION_DEF = /^([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)\s*=\s*([\s\S]+)$/;
const VARIABLE_DEF = /^([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)\s*([\s\S]+)$/;

export function classifyLine(source: string): LineClassification {
  const text = source.trim();
  if (!text) return { kind: "empty" };

  const fn = FUNCTION_DEF.exec(text);
  if (fn) {
    return {
      kind: "function",
      name: fn[1],
      params: fn[2]
        .split(",")
        .map((p) => p.trim())
        .filter(Boolean),
      body: fn[3].trim()
    };
  }

  const variable = VARIABLE_DEF.exec(text);
  if (variable) {
    return { kind: "variable", name: variable[1], expr: variable[2].trim() };
  }

  return { kind: "expression", expr: text };
}

function validateDefinition(
  classification: Extract<LineClassification, { kind: "function" }>,
  functions: UserFunction[]
): string | null {
  const { name, params, body } = classification;
  if (!IDENT.test(name) || isReservedName(name)) return `"${name}" is a reserved name.`;
  if (params.length === 0 || params.length > MAX_PARAMS) {
    return `Functions take 1–${MAX_PARAMS} parameters.`;
  }
  if (params.some((p) => !IDENT.test(p) || isReservedName(p))) {
    return "Parameter names must be plain identifiers.";
  }
  if (new Set(params).size !== params.length) return "Duplicate parameter name.";
  if (!body) return "The function body is empty.";
  if (body.length > MAX_NOTEBOOK_SOURCE) return "The function body is too long.";

  const candidate: UserFunction = { name, params, body };
  const compiled = compileUserFunctions([...functions, candidate]);
  const failure = compiled.errors.find((message) => message.startsWith(`${name}(`));
  return failure ?? null;
}

/** Fast, exact number text for substitution (no grouping separators). */
function literal(value: number): string {
  return `(${String(value)})`;
}

/**
 * Replaces `#2` and `ans` with the numeric literals of earlier lines.
 * A reference to a line without a numeric result is an error, not a zero.
 */
export function resolveReferences(
  source: string,
  values: (number | null)[],
  ans: number | null
): { ok: true; text: string } | { ok: false; error: string } {
  const missing = new Set<number>();
  let text = source.replace(/#\s*(\d+)/g, (match, digits: string) => {
    const index = Number(digits);
    if (index < 1 || index > values.length) {
      missing.add(index);
      return match;
    }
    const value = values[index - 1];
    if (value === null || value === undefined) {
      missing.add(index);
      return match;
    }
    return literal(value);
  });

  if (missing.size > 0) {
    const names = [...missing].sort((a, b) => a - b).map((n) => `#${n}`);
    return { ok: false, error: `${names.join(", ")} has no numeric result on that line.` };
  }

  if (/\bans\b/.test(text)) {
    if (ans === null) return { ok: false, error: "There is no earlier result for ans." };
    text = text.replace(/\bans\b/g, literal(ans));
  }

  return { ok: true, text };
}

function formatValue(re: number, im: number): string {
  if (im !== 0) return formatComplex({ re, im });
  return formatNumber(re);
}

export function evaluateNotebook(
  cells: NotebookCell[],
  options: { workspace: WorkspaceState }
): NotebookRun {
  const workspace = options.workspace;
  const capped = cells.length > MAX_NOTEBOOK_CELLS;
  const list = cells.slice(0, MAX_NOTEBOOK_CELLS);

  const vars: Record<string, number> = { ...workspace.variables };
  const functions: UserFunction[] = [...workspace.functions];
  const definedVariables: Record<string, number> = {};
  const definedFunctions: UserFunction[] = [];

  const lines: NotebookLineResult[] = [];
  const values: (number | null)[] = [];
  let ans: number | null = null;

  for (let i = 0; i < list.length; i += 1) {
    const cell = list[i];
    const source = cell.source.slice(0, MAX_NOTEBOOK_SOURCE);
    const base: NotebookLineResult = {
      id: cell.id,
      index: i + 1,
      source,
      resolved: source,
      kind: "empty",
      text: "",
      numeric: null,
      warnings: []
    };

    const classification = classifyLine(source);
    if (classification.kind === "empty") {
      lines.push(base);
      values.push(null);
      continue;
    }

    if (classification.kind === "function") {
      const problem = validateDefinition(classification, functions);
      if (problem) {
        lines.push({ ...base, kind: "error", error: problem, text: problem });
        values.push(null);
        continue;
      }
      const fn: UserFunction = {
        name: classification.name,
        params: classification.params,
        body: classification.body
      };
      functions.push(fn);
      definedFunctions.push(fn);
      lines.push({
        ...base,
        kind: "definition",
        text: `${fn.name}(${fn.params.join(", ")}) defined`
      });
      values.push(null);
      continue;
    }

    const resolved = resolveReferences(classification.expr, values, ans);
    if (!resolved.ok) {
      lines.push({ ...base, kind: "error", error: resolved.error, text: resolved.error });
      values.push(null);
      continue;
    }

    if (classification.kind === "variable" && isReservedName(classification.name)) {
      const problem = `"${classification.name}" is a reserved name.`;
      lines.push({ ...base, resolved: resolved.text, kind: "error", error: problem, text: problem });
      values.push(null);
      continue;
    }

    const result = evaluate(resolved.text, {
      angleMode: workspace.angleMode,
      precision: workspace.precision,
      vars,
      functions,
      trace: false,
      useWorkspace: false
    });

    const warnings = [...result.warnings];
    if (result.error) {
      lines.push({
        ...base,
        resolved: resolved.text,
        kind: "error",
        error: result.error,
        text: result.error,
        warnings
      });
      values.push(null);
      continue;
    }

    const { re, im } = result.value;
    if (!Number.isFinite(re) || !Number.isFinite(im)) {
      const problem = "The result is not a finite number.";
      lines.push({ ...base, resolved: resolved.text, kind: "error", error: problem, text: problem, warnings });
      values.push(null);
      continue;
    }

    if (classification.kind === "variable") {
      if (im !== 0) {
        const problem = "A variable can only hold a real number.";
        lines.push({ ...base, resolved: resolved.text, kind: "error", error: problem, text: problem, warnings });
        values.push(null);
        continue;
      }
      vars[classification.name] = re;
      definedVariables[classification.name] = re;
      lines.push({
        ...base,
        resolved: resolved.text,
        kind: "definition",
        text: `${classification.name} = ${formatNumber(re)}`,
        numeric: re,
        warnings
      });
      values.push(re);
      ans = re;
      continue;
    }

    const text = formatValue(re, im);
    lines.push({
      ...base,
      resolved: resolved.text,
      kind: "expression",
      text,
      numeric: im === 0 ? re : null,
      warnings
    });
    values.push(im === 0 ? re : null);
    if (im === 0) ans = re;
  }

  return { lines, variables: definedVariables, functions: definedFunctions, capped };
}
