// Linear algebra: determinant, inverse, rank, multiplication and eigenvalues.

import { Cx, abs as cabs, add, cx, div, mul, sub } from "./complex";

export type Matrix = number[][];

export const identity = (n: number): Matrix =>
  Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)));

export function zeroMatrix(rows: number, cols: number): Matrix {
  return Array.from({ length: rows }, () => Array.from({ length: cols }, () => 0));
}

export function shape(m: Matrix): { rows: number; cols: number } {
  return { rows: m.length, cols: m[0]?.length ?? 0 };
}

function maxAbs(a: Matrix): number {
  let largest = 0;
  for (const row of a) {
    for (const value of row) {
      if (Number.isFinite(value)) largest = Math.max(largest, Math.abs(value));
    }
  }
  return largest;
}

/**
 * Pivot tolerance relative to the entries. A fixed 1e-14 threshold declares any
 * matrix scaled below 1e-14 singular, so diag(1e-15, 1e-15) returned det 0 and
 * rank 0 even though it is perfectly invertible.
 */
function pivotTolerance(a: Matrix): number {
  const n = Math.max(1, a.length);
  return maxAbs(a) * Number.EPSILON * n * 32;
}

function requireSameShape(a: Matrix, b: Matrix, operation: string): void {
  const left = shape(a);
  const right = shape(b);
  if (left.rows !== right.rows || left.cols !== right.cols) {
    throw new Error(
      `${operation} needs matrices of the same size; got ${left.rows}×${left.cols} and ${right.rows}×${right.cols}.`
    );
  }
}

export function addM(a: Matrix, b: Matrix): Matrix {
  requireSameShape(a, b, "Addition");
  return a.map((row, i) => row.map((v, j) => v + b[i][j]));
}

export function subM(a: Matrix, b: Matrix): Matrix {
  requireSameShape(a, b, "Subtraction");
  return a.map((row, i) => row.map((v, j) => v - b[i][j]));
}

export function scaleM(a: Matrix, k: number): Matrix {
  return a.map((row) => row.map((v) => v * k));
}

export function mulM(a: Matrix, b: Matrix): Matrix {
  const left = shape(a);
  const right = shape(b);
  if (left.cols !== right.rows) {
    throw new Error(
      `Cannot multiply a ${left.rows}×${left.cols} matrix by a ${right.rows}×${right.cols} matrix: A's columns must equal B's rows.`
    );
  }
  const out = zeroMatrix(left.rows, right.cols);
  for (let i = 0; i < left.rows; i++) {
    for (let j = 0; j < right.cols; j++) {
      let sum = 0;
      for (let k = 0; k < left.cols; k++) sum += a[i][k] * b[k][j];
      out[i][j] = sum;
    }
  }
  return out;
}

export function transpose(a: Matrix): Matrix {
  const { rows, cols } = shape(a);
  return Array.from({ length: cols }, (_, j) => Array.from({ length: rows }, (_, i) => a[i][j]));
}

export function trace(a: Matrix): number {
  let sum = 0;
  for (let i = 0; i < Math.min(a.length, a[0]?.length ?? 0); i++) sum += a[i][i];
  return sum;
}

/** Determinant by LU decomposition with partial pivoting. */
export function determinant(a: Matrix): number {
  const n = a.length;
  if (n === 0) return 0;
  if (a.some((row) => row.length !== n)) return NaN;
  if (maxAbs(a) === 0) return 0;
  const m = a.map((row) => row.slice());
  const tolerance = pivotTolerance(a);
  let det = 1;
  for (let col = 0; col < n; col++) {
    let pivot = col;
    for (let r = col + 1; r < n; r++) {
      if (Math.abs(m[r][col]) > Math.abs(m[pivot][col])) pivot = r;
    }
    if (Math.abs(m[pivot][col]) <= tolerance) return 0;
    if (pivot !== col) {
      [m[pivot], m[col]] = [m[col], m[pivot]];
      det = -det;
    }
    det *= m[col][col];
    for (let r = col + 1; r < n; r++) {
      const factor = m[r][col] / m[col][col];
      for (let c = col; c < n; c++) m[r][c] -= factor * m[col][c];
    }
  }
  return det;
}

/** Gauss–Jordan inverse. */
export function inverse(a: Matrix): Matrix | null {
  const n = a.length;
  if (n === 0 || a.some((row) => row.length !== n)) return null;
  const m = a.map((row, i) => [...row, ...identity(n)[i]]);
  const tolerance = pivotTolerance(a);
  for (let col = 0; col < n; col++) {
    let pivot = col;
    for (let r = col + 1; r < n; r++) {
      if (Math.abs(m[r][col]) > Math.abs(m[pivot][col])) pivot = r;
    }
    if (Math.abs(m[pivot][col]) <= tolerance) return null;
    [m[pivot], m[col]] = [m[col], m[pivot]];
    const p = m[col][col];
    for (let c = 0; c < 2 * n; c++) m[col][c] /= p;
    for (let r = 0; r < n; r++) {
      if (r === col) continue;
      const f = m[r][col];
      if (f === 0) continue;
      for (let c = 0; c < 2 * n; c++) m[r][c] -= f * m[col][c];
    }
  }
  const inverted = m.map((row) => row.slice(n));
  // Overflow (an inverse beyond the double range) is not a usable answer.
  if (!inverted.every((row) => row.every((value) => Number.isFinite(value)))) return null;
  return inverted;
}

export function rank(a: Matrix): number {
  const m = a.map((row) => row.slice());
  const rows = m.length;
  const cols = m[0]?.length ?? 0;
  const tolerance = pivotTolerance(a);
  let r = 0;
  for (let col = 0; col < cols && r < rows; col++) {
    let pivot = r;
    for (let i = r + 1; i < rows; i++) {
      if (Math.abs(m[i][col]) > Math.abs(m[pivot][col])) pivot = i;
    }
    if (Math.abs(m[pivot][col]) <= tolerance) continue;
    [m[pivot], m[r]] = [m[r], m[pivot]];
    const p = m[r][col];
    for (let c = col; c < cols; c++) m[r][c] /= p;
    for (let i = 0; i < rows; i++) {
      if (i === r) continue;
      const f = m[i][col];
      if (f === 0) continue;
      for (let c = col; c < cols; c++) m[i][c] -= f * m[r][c];
    }
    r++;
  }
  return r;
}

/** Characteristic-polynomial coefficients (highest power first) via interpolation. */
export function charPoly(a: Matrix): number[] {
  const n = a.length;
  const nodes = Array.from({ length: n + 1 }, (_, k) => k - n / 2);
  const values = nodes.map((t) => {
    const shifted = a.map((row, i) => row.map((v, j) => v - (i === j ? t : 0)));
    return determinant(shifted);
  });
  // Lagrange interpolation → monomial coefficients.
  const coeffs = new Array(n + 1).fill(0);
  for (let i = 0; i <= n; i++) {
    // Build the basis polynomial for node i.
    let basis = [1];
    let denom = 1;
    for (let j = 0; j <= n; j++) {
      if (i === j) continue;
      basis = polyMul(basis, [-nodes[j], 1]);
      denom *= nodes[i] - nodes[j];
    }
    const factor = values[i] / denom;
    for (let k = 0; k < basis.length; k++) coeffs[k] += factor * basis[k];
  }
  // The interpolation above builds ascending powers; polynomials are consumed
  // highest-power-first (monic), so present them that way.
  return coeffs
    .reverse()
    .map((c) => (Math.abs(c) < 1e-12 ? 0 : c));
}

function polyMul(a: number[], b: number[]): number[] {
  const out = new Array(a.length + b.length - 1).fill(0);
  for (let i = 0; i < a.length; i++) {
    for (let j = 0; j < b.length; j++) out[i + j] += a[i] * b[j];
  }
  return out;
}

/** Durand–Kerner root finder for a monic polynomial given highest-first coefficients. */
export function polyRoots(coeffs: number[]): Cx[] {
  let c = coeffs.slice();
  const leading = Math.max(...c.map((value) => Math.abs(value)), 0);
  while (c.length > 1 && Math.abs(c[0]) <= 1e-14 * leading) c = c.slice(1);
  const n = c.length - 1;
  if (n < 1) return [];
  const monic = c.map((v) => v / c[0]);
  const roots: Cx[] = Array.from({ length: n }, (_, k) => {
    const angle = (2 * Math.PI * k) / n;
    const radius = 0.4 + Math.abs(monic[n]) ** (1 / n);
    return cx(radius * Math.cos(angle), radius * Math.sin(angle));
  });

  const evaluatePoly = (z: Cx): Cx => {
    let acc = cx(monic[0]);
    for (let i = 1; i <= n; i++) acc = add(mul(acc, z), cx(monic[i]));
    return acc;
  };

  for (let iter = 0; iter < 800; iter++) {
    let maxDelta = 0;
    for (let i = 0; i < n; i++) {
      let denom = cx(1);
      for (let j = 0; j < n; j++) {
        if (i === j) continue;
        denom = mul(denom, sub(roots[i], roots[j]));
      }
      if (cabs(denom) < 1e-300) continue;
      const delta = div(evaluatePoly(roots[i]), denom);
      roots[i] = sub(roots[i], delta);
      maxDelta = Math.max(maxDelta, cabs(delta));
    }
    if (maxDelta < 1e-14) break;
  }
  return roots.map((z) => ({
    re: Math.abs(z.re) < 1e-10 ? 0 : z.re,
    im: Math.abs(z.im) < 1e-10 ? 0 : z.im
  }));
}

export interface EigenResult {
  eigenvalues: Cx[];
  vectors: Cx[][];
  charPoly: number[];
  note: string;
}

export function eigen(a: Matrix): EigenResult {
  const coeffs = charPoly(a);
  const values = polyRoots(coeffs);
  const vectors = values.map((lambda) => nullVector(a, lambda));
  return {
    eigenvalues: values,
    vectors,
    charPoly: coeffs,
    note:
      "Eigenvalues are roots of the characteristic polynomial det(A − λI) = 0, found with the Durand–Kerner iteration; each eigenvector spans the null space of A − λI."
  };
}

/** One unit vector in the null space of (A − λI), computed in complex arithmetic. */
function nullVector(a: Matrix, lambda: Cx): Cx[] {
  const n = a.length;
  const m: Cx[][] = a.map((row, i) =>
    row.map((v, j) => (i === j ? sub(cx(v), lambda) : cx(v)))
  );

  // Tolerances follow the scale of A: an eigenvector of a matrix with entries
  // around 1e-12 needs the same relative slack as one with entries around 1.
  const scale = maxAbs(a) || 1;
  const tolerance = Math.max(Number.MIN_VALUE, scale * 1e-10);
  let row = 0;
  const pivots: number[] = [];
  for (let col = 0; col < n && row < n; col++) {
    let best = row;
    for (let i = row + 1; i < n; i++) {
      if (cabs(m[i][col]) > cabs(m[best][col])) best = i;
    }
    if (cabs(m[best][col]) <= tolerance) continue;
    [m[row], m[best]] = [m[best], m[row]];
    const p = m[row][col];
    for (let c = col; c < n; c++) m[row][c] = div(m[row][c], p);
    for (let i = 0; i < n; i++) {
      if (i === row) continue;
      const f = m[i][col];
      if (cabs(f) <= tolerance * 1e-4) continue;
      for (let c = col; c < n; c++) m[i][c] = sub(m[i][c], mul(f, m[row][c]));
    }
    pivots.push(col);
    row++;
  }

  const free = [...Array(n).keys()].find((c) => !pivots.includes(c)) ?? n - 1;
  const v: Cx[] = Array.from({ length: n }, () => cx(0));
  v[free] = cx(1);
  for (let i = pivots.length - 1; i >= 0; i--) {
    const col = pivots[i];
    v[col] = mul(cx(-1, 0), m[i][free]);
  }
  const norm = Math.hypot(...v.map(cabs)) || 1;
  return v.map((z) => cx(z.re / norm, z.im / norm));
}

export function formatMatrix(m: Matrix, digits = 4): string {
  return m
    .map((row) =>
      row
        .map((v) => {
          const rounded = Math.abs(v) < 1e-12 ? 0 : v;
          return rounded.toFixed(digits).replace(/\.?0+$/, "").padStart(digits + 3);
        })
        .join(" ")
    )
    .join("\n");
}

export function formatComplexRow(v: Cx[], digits = 4): string {
  return v
    .map((z) => {
      const re = Math.abs(z.re) < 1e-10 ? 0 : z.re;
      const im = Math.abs(z.im) < 1e-10 ? 0 : z.im;
      const reText = re.toFixed(digits).replace(/\.?0+$/, "");
      if (im === 0) return reText;
      const imText = `${Math.abs(im).toFixed(digits).replace(/\.?0+$/, "")}i`;
      return `${reText} ${im < 0 ? "−" : "+"} ${imText}`;
    })
    .join(",  ");
}
