import { describe, expect, it } from "vitest";
import {
  determinant,
  identity,
  inverse,
  luDecompose,
  matrixPower,
  mulM,
  qrDecompose,
  qrEigen,
  type Matrix
} from "../matrix";
import { rk4Step, slopeField, solveRk4 } from "../ode";

function maxDifference(a: Matrix, b: Matrix): number {
  let worst = 0;
  for (let i = 0; i < a.length; i++) {
    for (let j = 0; j < a[i].length; j++) worst = Math.max(worst, Math.abs(a[i][j] - b[i][j]));
  }
  return worst;
}

describe("LU decomposition", () => {
  it("reconstructs P·A = L·U", () => {
    const a: Matrix = [
      [4, 3],
      [6, 3]
    ];
    const { L, U, P, singular } = luDecompose(a);
    expect(singular).toBe(false);
    expect(maxDifference(mulM(P, a), mulM(L, U))).toBeLessThan(1e-12);
    expect(L[0][0]).toBe(1);
    expect(L[1][0]).not.toBe(0);
    expect(U[1][0]).toBe(0);
  });

  it("flags a singular matrix instead of dividing by zero", () => {
    const result = luDecompose([
      [1, 2],
      [2, 4]
    ]);
    expect(result.singular).toBe(true);
  });

  it("rejects non-square input", () => {
    expect(() =>
      luDecompose([
        [1, 2, 3],
        [4, 5, 6]
      ])
    ).toThrow(/square/i);
  });
});

describe("QR decomposition", () => {
  it("builds orthonormal Q and A = Q·R for a square matrix", () => {
    const a: Matrix = [
      [1, 2],
      [3, 4]
    ];
    const { Q, R } = qrDecompose(a);
    const qtq = mulM(
      Q.map((row, i) => row.map((_, j) => Q[j][i])),
      Q
    );
    expect(maxDifference(qtq, identity(2))).toBeLessThan(1e-12);
    expect(maxDifference(mulM(Q, R), a)).toBeLessThan(1e-12);
    expect(Math.abs(R[1][0])).toBeLessThan(1e-12);
  });

  it("handles tall matrices", () => {
    const a: Matrix = [
      [1, 2],
      [3, 4],
      [5, 6]
    ];
    const { Q, R } = qrDecompose(a);
    expect(Q.length).toBe(3);
    expect(Q[0].length).toBe(2);
    expect(maxDifference(mulM(Q, R), a)).toBeLessThan(1e-12);
  });

  it("rejects wide matrices", () => {
    expect(() => qrDecompose([[1, 2, 3]])).toThrow(/rows/i);
  });
});

describe("matrix powers", () => {
  const a: Matrix = [
    [1, 1],
    [0, 1]
  ];

  it("returns the identity for n = 0", () => {
    expect(maxDifference(matrixPower(a, 0)!, identity(2))).toBe(0);
  });

  it("matches repeated multiplication", () => {
    expect(maxDifference(matrixPower(a, 5)!, [
      [1, 5],
      [0, 1]
    ])).toBeLessThan(1e-12);
  });

  it("inverts for negative exponents", () => {
    const inversePower = matrixPower(a, -1)!;
    expect(maxDifference(mulM(a, inversePower), identity(2))).toBeLessThan(1e-12);
  });

  it("refuses negative powers of a singular matrix", () => {
    expect(
      matrixPower(
        [
          [1, 2],
          [2, 4]
        ],
        -2
      )
    ).toBeNull();
  });

  it("validates dimensions and the exponent", () => {
    expect(() => matrixPower([[1, 2, 3]], 2)).toThrow(/square/i);
    expect(() => matrixPower(a, 1.5)).toThrow(/integer/i);
  });
});

describe("QR eigenvalues", () => {
  const sortedReal = (values: ReturnType<typeof qrEigen>["values"]) =>
    values.map((z) => z.re).sort((x, y) => x - y);

  it("finds the eigenvalues of a diagonal matrix", () => {
    const result = qrEigen([
      [2, 0],
      [0, 3]
    ]);
    expect(result.converged).toBe(true);
    expect(sortedReal(result.values)).toEqual([2, 3]);
  });

  it("matches the known spectrum of a symmetric 3×3 matrix", () => {
    const result = qrEigen([
      [2, 1, 0],
      [1, 2, 1],
      [0, 1, 2]
    ]);
    const expected = [2 - Math.SQRT2, 2, 2 + Math.SQRT2];
    const actual = sortedReal(result.values);
    expect(actual.length).toBe(3);
    for (let i = 0; i < expected.length; i++) {
      expect(Math.abs(actual[i] - expected[i])).toBeLessThan(1e-6);
    }
    for (const value of result.values) expect(Math.abs(value.im)).toBeLessThan(1e-8);
  });

  it("returns a complex pair for a rotation matrix", () => {
    const result = qrEigen([
      [0, -1],
      [1, 0]
    ]);
    const parts = result.values.map((z) => `${z.re.toFixed(6)}:${z.im.toFixed(6)}`).sort();
    expect(parts).toEqual(["0.000000:-1.000000", "0.000000:1.000000"]);
  });

  it("rejects non-square input", () => {
    expect(() => qrEigen([[1, 2, 3]])).toThrow(/square/i);
  });
});

describe("RK4 integration", () => {
  it("takes one accurate step for y' = y", () => {
    // Fourth order: h = 0.1 leaves a local error under 1e-7.
    expect(rk4Step((_, y) => y, 0, 1, 0.1)).toBeCloseTo(Math.exp(0.1), 6);
  });

  it("solves y' = y from 0 to 2 within 1e-4", () => {
    const solution = solveRk4((_, y) => y, 0, 1, 2, 0.01);
    expect(solution.error).toBeUndefined();
    expect(solution.finished).toBe(true);
    const last = solution.samples[solution.samples.length - 1];
    expect(Math.abs(last.y - Math.exp(2))).toBeLessThan(1e-4);
  });

  it("reports invalid step sizes and non-finite start values", () => {
    expect(solveRk4((_, y) => y, 0, 1, 1, 0).error).toMatch(/step size/i);
    expect(solveRk4((_, y) => y, Number.NaN, 1, 1, 0.1).error).toBeTruthy();
  });

  it("caps the number of steps so a tiny h cannot hang", () => {
    const result = solveRk4((_, y) => y, 0, 1, 1, 1e-7);
    expect(result.error).toMatch(/limit/i);
    expect(result.samples.length).toBe(0);
  });

  it("stops cleanly when the solution leaves the finite range", () => {
    const result = solveRk4((x, y) => (x > 0.5 ? Number.NaN : y), 0, 1, 1, 0.05);
    expect(result.finished).toBe(false);
    expect(result.error).toMatch(/finite/i);
  });
});

describe("slope fields", () => {
  it("skips undefined slopes and keeps unit screen directions", () => {
    const field = slopeField((x) => (Math.abs(x) < 1e-9 ? Number.NaN : 1), { xMin: -1, xMax: 1, yMin: -1, yMax: 1 }, 4, 4);
    expect(field.skipped).toBeGreaterThan(0);
    expect(field.segments.length).toBeGreaterThan(0);
    for (const segment of field.segments) {
      expect(Number.isFinite(segment.px)).toBe(true);
      expect(Number.isFinite(segment.py)).toBe(true);
      expect(Math.hypot(segment.px, segment.py)).toBeCloseTo(1, 10);
    }
  });

  it("returns nothing for a degenerate window", () => {
    expect(slopeField((_, y) => y, { xMin: 0, xMax: 0, yMin: -1, yMax: 1 }).segments).toEqual([]);
  });

  it("stays consistent with exact solutions for y' = y", () => {
    const solution = solveRk4((_, y) => y, 0, 1, 1, 0.001);
    const last = solution.samples[solution.samples.length - 1];
    expect(Math.abs(last.y - Math.E)).toBeLessThan(1e-6);
    expect(determinant([[1]])).toBe(1);
    expect(inverse([[2]])).toEqual([[0.5]]);
  });
});
