// Regression tests for the edge cases found in the hardening audit. Each test
// pins behaviour that was previously wrong (see the audit findings).

import { describe, expect, it } from "vitest";
import { evaluate } from "./expr";
import { integrate, limit, taylor } from "./calculus";
import { determinant, inverse, mulM, rank } from "./matrix";
import { describeValue } from "./format";
import { nCr, nPr } from "./special";
import {
  binomialSummary,
  describe as describeStats,
  oneSampleT,
  poissonPmf
} from "./stats";
import { convert } from "./units";
import { parseSet, setOperations } from "./logic";
import { buildScene } from "./graph2d";
import { buildScene3D } from "./graph3d";

const valueOf = (expression: string, angleMode: "rad" | "deg" = "rad") =>
  evaluate(expression, { angleMode }).value;

const relativeError = (actual: number, expected: number) =>
  Math.abs(actual / expected - 1);

describe("parser semantics", () => {
  it("keeps right-associative powers and unary minus precedence", () => {
    expect(valueOf("2^3^2").re).toBe(512);
    expect(valueOf("-2^2").re).toBe(-4);
    expect(valueOf("(-2)^2").re).toBe(4);
  });

  it("supports implicit multiplication", () => {
    expect(valueOf("2(3+4)").re).toBe(14);
    expect(valueOf("2sin(30)", "deg").re).toBeCloseTo(1, 12);
  });

  it("applies degree mode to trig and inverse trig", () => {
    expect(valueOf("asin(1)", "deg").re).toBeCloseTo(90, 10);
    expect(valueOf("sin(pi/2)").re).toBeCloseTo(1, 12);
  });

  it("reports deep nesting instead of overflowing the stack", () => {
    const nested = "(".repeat(5000) + "1" + ")".repeat(5000);
    expect(evaluate(nested).error).toMatch(/nests too deeply/i);
  });

  it("reports over-long expressions instead of freezing", () => {
    expect(evaluate("1" + "+1".repeat(4000)).error).toMatch(/too long/i);
  });
});

describe("complex values", () => {
  it("returns the complex root of a negative number", () => {
    const root = valueOf("sqrt(-4)");
    expect(root.re).toBe(0);
    expect(root.im).toBe(2);
  });

  it("uses the principal branch for ln(-1)", () => {
    const log = valueOf("ln(-1)");
    expect(log.re).toBeCloseTo(0, 12);
    expect(log.im).toBeCloseTo(Math.PI, 12);
  });

  it("formats a negative imaginary part with a real minus sign", () => {
    const forms = describeValue({ re: 1, im: -2 });
    expect(forms.scientific).not.toContain("+ -");
    expect(forms.scientific).toContain("−");
  });
});

describe("Taylor coefficients", () => {
  it("divides the nth derivative by n! for every order", () => {
    const cos = taylor("cos(x)", 0, 2, "rad").coefficients;
    expect(cos[0]).toBeCloseTo(1, 6);
    expect(cos[2]).toBeCloseTo(-0.5, 3);
    const exp = taylor("exp(x)", 0, 2, "rad").coefficients;
    expect(exp[2]).toBeCloseTo(0.5, 3);
  });
});

describe("integration", () => {
  it("integrates a smooth function", () => {
    expect(integrate("sqrt(x)", 0, 1, "rad").value).toBeCloseTo(2 / 3, 6);
  });

  it("refuses to invent a value across a pole", () => {
    const result = integrate("1/x", -1, 1, "rad");
    expect(result.error).toBeTruthy();
    expect(Number.isNaN(result.value)).toBe(true);
  });
});

describe("limits", () => {
  it("finds a removable-limit value", () => {
    expect(limit("sin(x)/x", 0, "rad").value).toBeCloseTo(1, 6);
  });

  it("reports the two-sided pole at 1/x instead of a bare 'does not exist'", () => {
    const result = limit("1/x", 0, "rad");
    expect(result.display).toContain("±∞");
  });
});

describe("matrix conditioning", () => {
  it("keeps a small-scaled matrix non-singular", () => {
    const det = determinant([
      [1e-15, 0],
      [0, 1e-15]
    ]);
    expect(relativeError(det, 1e-30)).toBeLessThan(1e-6);
  });

  it("inverts a small-scaled matrix", () => {
    const inv = inverse([
      [1e-13, 0],
      [0, 1e-13]
    ]);
    expect(inv).not.toBeNull();
    expect(relativeError(inv![0][0], 1e13)).toBeLessThan(1e-9);
  });

  it("reports full rank for a small-scaled matrix", () => {
    expect(
      rank([
        [1e-11, 0],
        [0, 1e-11]
      ])
    ).toBe(2);
  });

  it("still recognises a genuinely singular matrix", () => {
    expect(
      determinant([
        [1, 2],
        [2, 4]
      ])
    ).toBe(0);
    expect(
      inverse([
        [1, 2],
        [2, 4]
      ])
    ).toBeNull();
  });

  it("rejects incompatible multiplication instead of returning garbage", () => {
    expect(() =>
      mulM(
        [
          [1, 2],
          [3, 4]
        ],
        [
          [1, 0, 0],
          [0, 1, 0],
          [0, 0, 1]
        ]
      )
    ).toThrow(/columns must equal/i);
  });
});

describe("combinatorics", () => {
  it("returns 0 when choosing more items than exist", () => {
    expect(nCr(5, 7)).toBe(0);
    expect(nPr(3, 5)).toBe(0);
    expect(nCr(5, 2)).toBe(10);
  });

  it("rejects negative inputs", () => {
    expect(Number.isNaN(nPr(-1, 2))).toBe(true);
    expect(Number.isNaN(nCr(-1, 2))).toBe(true);
  });
});

describe("statistics guards", () => {
  it("handles empty and single-value samples", () => {
    expect(describeStats([])).toBeNull();
    const single = describeStats([5])!;
    expect(single.mean).toBe(5);
    expect(Number.isNaN(single.varianceSample)).toBe(true);
  });

  it("declines a t-test on zero variance", () => {
    expect(oneSampleT([5, 5, 5], 5)).toBeNull();
  });

  it("keeps the degenerate binomial and Poisson cases finite", () => {
    expect(binomialSummary(4, 0, 0)!.pmf).toBe(1);
    expect(binomialSummary(4, 1, 4)!.pmf).toBe(1);
    expect(poissonPmf(0, 0)).toBe(1);
    expect(poissonPmf(0, 3)).toBe(0);
  });
});

describe("unit conversion", () => {
  it("applies the affine temperature transform", () => {
    expect(convert("temperature", "C", "F", 100)!.value).toBeCloseTo(212, 9);
    expect(convert("temperature", "F", "C", 32)!.value).toBeCloseTo(0, 9);
    expect(convert("temperature", "K", "C", 0)!.value).toBeCloseTo(-273.15, 9);
    expect(convert("temperature", "C", "K", 0)!.value).toBeCloseTo(273.15, 9);
  });

  it("applies multiplicative conversions", () => {
    expect(convert("length", "km", "m", 1)!.value).toBe(1000);
    expect(convert("time", "h", "s", 1)!.value).toBe(3600);
  });
});

describe("sets", () => {
  it("orders numeric sets numerically everywhere", () => {
    expect(parseSet("10, 2, 1")).toEqual(["1", "2", "10"]);
    expect(setOperations(["10", "2"], ["2"]).union).toEqual(["2", "10"]);
  });
});

describe("2D sampling", () => {
  const sceneFor = (expression: string) =>
    buildScene(
      { xMin: -6.3, xMax: 6.3, yMin: -6, yMax: 6 },
      { width: 900, height: 600 },
      [
        {
          id: "layer",
          kind: "function",
          color: "#fff",
          visible: true,
          f: expression,
          g: "",
          data: "",
          t0: 0,
          t1: 6.283,
          derive: "none"
        }
      ],
      { grid: true, labels: true, minorGrid: true, gridStyle: "lines" },
      "rad"
    );

  // A segment that starts above the window and ends below it (or vice versa)
  // is the false vertical line an asymptote used to draw.
  const crossings = (scene: ReturnType<typeof sceneFor>) => {
    const top = scene.height;
    let count = 0;
    for (const path of scene.paths) {
      const ys = [...path.d.matchAll(/[ML]\s*(-?[\d.e+]+)\s+(-?[\d.e+]+)/gi)].map((match) =>
        Number(match[2])
      );
      for (let i = 1; i < ys.length; i++) {
        const spans = (ys[i - 1] < 0 && ys[i] > top) || (ys[i - 1] > top && ys[i] < 0);
        if (spans) count += 1;
      }
    }
    return count;
  };

  it("does not join tan(x) across its asymptotes", () => {
    const scene = sceneFor("tan(x)");
    expect(scene.paths.length).toBeGreaterThan(1);
    expect(crossings(scene)).toBe(0);
  });

  it("does not join 1/x across the origin", () => {
    const scene = sceneFor("1/x");
    expect(crossings(scene)).toBe(0);
  });

  it("keeps a continuous curve in one piece", () => {
    expect(sceneFor("sin(x)").paths.length).toBe(1);
  });
});

describe("3D surface", () => {
  it("centres a constant surface instead of pinning it to the floor", () => {
    const scene = buildScene3D(
      { width: 400, height: 300 },
      {
        expr: "4",
        angleMode: "rad",
        xMin: -2,
        xMax: 2,
        yMin: -2,
        yMax: 2,
        resolution: 16,
        yaw: -0.65,
        pitch: 0.52,
        zoom: 1,
        wireframe: false
      }
    );
    expect(scene.error).toBeUndefined();
    expect(scene.zMin).toBeLessThan(4);
    expect(scene.zMax).toBeGreaterThan(4);
  });
});
