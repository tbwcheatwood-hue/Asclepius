import { beforeEach, describe, expect, it } from "vitest";
import { compile, evaluate } from "../expr";
import { convert } from "../units";
import {
  defineSymbol,
  emptyDocument,
  parseWorkspaceDocument,
  resetWorkspace,
  sanitizeWorkspace,
  setVariable,
  upsertFunction
} from "../workspace";

const real = (input: string, options = {}): number => {
  const result = evaluate(input, options);
  expect(result.error).toBeUndefined();
  expect(result.value.im).toBe(0);
  return result.value.re;
};

beforeEach(() => {
  resetWorkspace();
});

describe("expression precedence", () => {
  it("multiplies before adding", () => {
    expect(real("2 + 3 * 4", { useWorkspace: false })).toBe(14);
  });

  it("treats powers as right-associative", () => {
    expect(real("2^3^2", { useWorkspace: false })).toBe(512);
  });

  it("applies unary minus after the power", () => {
    expect(real("-2^2", { useWorkspace: false })).toBe(-4);
  });

  it("reads implicit multiplication", () => {
    expect(real("2(3 + 4)", { useWorkspace: false })).toBe(14);
    expect(real("3pi", { useWorkspace: false })).toBeCloseTo(3 * Math.PI, 12);
  });

  it("supports factorial and percent postfix operators", () => {
    expect(real("5!", { useWorkspace: false })).toBe(120);
    expect(real("50%", { useWorkspace: false })).toBe(0.5);
  });
});

describe("shared workspace symbols", () => {
  it("resolves variables defined in the workspace", () => {
    expect(setVariable("k", 5)).toBe(true);
    expect(real("k * 2")).toBe(10);
  });

  it("resolves custom functions, including nested and composed ones", () => {
    expect(upsertFunction({ name: "f", params: ["x"], body: "x^3 - 2*x" })).toBe(true);
    expect(upsertFunction({ name: "g", params: ["x", "y"], body: "f(x) + cos(y)" })).toBe(true);
    expect(real("f(3)")).toBe(21);
    expect(real("g(2, 0)")).toBeCloseTo(4 + 1, 12);
  });

  it("checks the arity of a custom function", () => {
    upsertFunction({ name: "f", params: ["x"], body: "x^2" });
    const result = evaluate("f(1, 2)");
    expect(result.ok).toBe(false);
    expect(result.error).toContain("takes 1 argument");
  });

  it("stops runaway recursion with an error instead of hanging", () => {
    upsertFunction({ name: "loop", params: ["x"], body: "loop(x)" });
    const result = evaluate("loop(1)");
    expect(result.ok).toBe(false);
    expect(result.error).toContain("Recursion limit");
  });

  it("passes workspace symbols into compiled graph functions", () => {
    setVariable("a", 3);
    const fn = compile("a * x");
    expect(fn({ x: 2 }).re).toBe(6);
  });

  it("exposes parse errors for unknown functions", () => {
    const result = evaluate("nope(2)");
    expect(result.ok).toBe(false);
    expect(result.error).toContain("Unknown function");
  });
});

describe("angle modes", () => {
  it("evaluates gradians", () => {
    expect(real("sin(100)", { angleMode: "grad", useWorkspace: false })).toBeCloseTo(1, 12);
    expect(real("asin(1)", { angleMode: "grad", useWorkspace: false })).toBeCloseTo(100, 10);
  });

  it("evaluates degrees", () => {
    expect(real("sin(30)", { angleMode: "deg", useWorkspace: false })).toBeCloseTo(0.5, 12);
    expect(real("atan(1)", { angleMode: "deg", useWorkspace: false })).toBeCloseTo(45, 10);
  });
});

describe("high-precision mode", () => {
  it("adds 0.1 and 0.2 exactly", () => {
    expect(real("0.1 + 0.2", { precision: "high", useWorkspace: false })).toBe(0.3);
  });

  it("keeps the binary64 result without high precision", () => {
    expect(real("0.1 + 0.2", { useWorkspace: false })).not.toBe(0.3);
  });

  it("falls back to binary64 with a warning for complex branches", () => {
    const result = evaluate("sqrt(-4)", { precision: "high", useWorkspace: false });
    expect(result.ok).toBe(true);
    expect(result.value.re).toBe(0);
    expect(result.value.im).toBe(2);
    expect(result.warnings.some((warning) => warning.includes("High-precision mode"))).toBe(true);
  });
});

describe("unit conversions", () => {
  it("converts affine temperature scales", () => {
    expect(convert("temperature", "C", "F", 100)?.value).toBeCloseTo(212, 9);
    expect(convert("temperature", "F", "C", 32)?.value).toBeCloseTo(0, 9);
    expect(convert("temperature", "C", "K", 0)?.value).toBeCloseTo(273.15, 9);
    expect(convert("temperature", "K", "C", 0)?.value).toBeCloseTo(-273.15, 9);
  });

  it("round-trips and rejects unknown units", () => {
    const fahrenheit = convert("temperature", "C", "F", 37)?.value ?? NaN;
    expect(convert("temperature", "F", "C", fahrenheit)?.value).toBeCloseTo(37, 9);
    expect(convert("temperature", "C", "nope", 1)).toBeNull();
    expect(convert("nope", "C", "F", 1)).toBeNull();
  });
});

describe("workspace documents", () => {
  it("rejects reserved names and malformed definitions", () => {
    expect(defineSymbol("pi = 3").ok).toBe(false);
    expect(defineSymbol("f() = 1").ok).toBe(false);
    expect(defineSymbol("f(x) = x^2").ok).toBe(true);
  });

  it("drops invalid variables and functions when sanitising", () => {
    const state = sanitizeWorkspace({
      name: "Physics",
      angleMode: "grad",
      precision: "high",
      variables: { k: 5, bad: "nope", pi: 3 },
      functions: [
        { name: "f", params: ["x"], body: "x^2" },
        { name: "pi", params: ["x"], body: "x" },
        { name: "g", params: ["x", "x"], body: "x" }
      ]
    });
    expect(state.angleMode).toBe("grad");
    expect(state.precision).toBe("high");
    expect(state.variables).toEqual({ k: 5 });
    expect(state.functions.map((fn) => fn.name)).toEqual(["f"]);
  });

  it("round-trips a document and rejects the wrong version", () => {
    const document = { ...emptyDocument(), version: 2 as const };
    const parsed = parseWorkspaceDocument(JSON.parse(JSON.stringify(document)));
    expect(parsed.ok).toBe(true);
    expect(parseWorkspaceDocument({ ...document, version: 1 }).ok).toBe(false);
    expect(parseWorkspaceDocument("not a workspace").ok).toBe(false);
  });
});
