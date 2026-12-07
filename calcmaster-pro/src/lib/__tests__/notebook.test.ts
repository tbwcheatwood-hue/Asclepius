import { describe, expect, it } from "vitest";
import {
  classifyLine,
  evaluateNotebook,
  MAX_NOTEBOOK_CELLS,
  resolveReferences,
  type NotebookCell
} from "../notebook";
import { sanitizeWorkspace } from "../workspace";

const workspace = sanitizeWorkspace({ angleMode: "rad", variables: { g: 9 }, functions: [] });

function cells(...sources: string[]): NotebookCell[] {
  return sources.map((source, index) => ({ id: `line-${index + 1}`, source }));
}

describe("classifyLine", () => {
  it("splits definitions from expressions", () => {
    expect(classifyLine("k = 5").kind).toBe("variable");
    expect(classifyLine("f(x) = x^3 - 2*x")).toMatchObject({
      kind: "function",
      name: "f",
      params: ["x"],
      body: "x^3 - 2*x"
    });
    expect(classifyLine("g(x, y) = sin(x) + cos(y)")).toMatchObject({ kind: "function", params: ["x", "y"] });
    expect(classifyLine("2 + 2").kind).toBe("expression");
    expect(classifyLine("   ").kind).toBe("empty");
  });

  it("does not mistake equality for a definition", () => {
    expect(classifyLine("a == b").kind).toBe("expression");
    expect(classifyLine("x <= 3").kind).toBe("expression");
  });
});

describe("resolveReferences", () => {
  it("substitutes earlier line results", () => {
    const result = resolveReferences("#2 * 2 + #1", [4, 3], null);
    expect(result).toEqual({ ok: true, text: "(3) * 2 + (4)" });
  });

  it("replaces ans with the previous result", () => {
    expect(resolveReferences("ans + 1", [], 4)).toEqual({ ok: true, text: "(4) + 1" });
    expect(resolveReferences("ans + 1", [], null)).toMatchObject({ ok: false });
  });

  it("reports references to lines without a numeric result", () => {
    const missing = resolveReferences("#2 + #3", [1, null], null);
    expect(missing).toMatchObject({ ok: false });
    if (!missing.ok) expect(missing.error).toContain("#2, #3");
    expect(resolveReferences("#1 + 1", [], null)).toMatchObject({ ok: false });
  });
});

describe("evaluateNotebook", () => {
  it("carries variables downstream and recomputes when an upstream line changes", () => {
    const first = evaluateNotebook(cells("k = 2", "k * 3"), { workspace });
    expect(first.lines[0].text).toBe("k = 2");
    expect(first.lines[1].numeric).toBe(6);
    expect(first.variables).toEqual({ k: 2 });

    const edited = evaluateNotebook(cells("k = 5", "k * 3"), { workspace });
    expect(edited.lines[1].numeric).toBe(15);
  });

  it("defines functions that later lines can call", () => {
    const run = evaluateNotebook(cells("f(x) = x^2 + 1", "f(3)", "f(g)"), { workspace });
    expect(run.functions).toEqual([{ name: "f", params: ["x"], body: "x^2 + 1" }]);
    expect(run.lines[1].numeric).toBe(10);
    // g comes from the shared workspace (9), so f(g) = 82.
    expect(run.lines[2].numeric).toBe(82);
  });

  it("uses line references and ans", () => {
    const run = evaluateNotebook(cells("2 + 3", "#1 * 2", "ans + 1"), { workspace });
    expect(run.lines[1].numeric).toBe(10);
    expect(run.lines[2].numeric).toBe(11);
  });

  it("surfaces errors and stops propagating a value from a failed line", () => {
    const run = evaluateNotebook(cells("zzz + 1", "#1 + 2", "4 + 4"), { workspace });
    expect(run.lines[0].kind).toBe("error");
    expect(run.lines[0].error).toBeTruthy();
    expect(run.lines[1].kind).toBe("error");
    expect(run.lines[2].numeric).toBe(8);
  });

  it("rejects reserved names and complex variable values", () => {
    const run = evaluateNotebook(cells("sin = 3", "c = sqrt(-1)"), { workspace });
    expect(run.lines[0].kind).toBe("error");
    expect(run.lines[0].error).toContain("reserved");
    expect(run.lines[1].kind).toBe("error");
    expect(run.variables).toEqual({});
  });

  it("shows complex expression results but does not treat them as numeric", () => {
    const run = evaluateNotebook(cells("sqrt(-1)", "#1 + 1"), { workspace });
    expect(run.lines[0].kind).toBe("expression");
    expect(run.lines[0].numeric).toBeNull();
    expect(run.lines[0].text).toContain("i");
    expect(run.lines[1].kind).toBe("error");
  });

  it("caps the sheet at 200 lines", () => {
    const many = Array.from({ length: MAX_NOTEBOOK_CELLS + 5 }, (_, index) => `1 + ${index}`);
    const run = evaluateNotebook(cells(...many), { workspace });
    expect(run.capped).toBe(true);
    expect(run.lines).toHaveLength(MAX_NOTEBOOK_CELLS);
  });
});
