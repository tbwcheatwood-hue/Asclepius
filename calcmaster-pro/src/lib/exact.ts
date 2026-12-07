// Exact-ish display helpers: fractions (continued fractions) and closed-form
// identification of common irrationals so π, e and √2 are not lost to decimals.

export interface Fraction {
  n: number;
  d: number;
}

/** Best rational approximation of x with denominator <= maxDenominator. */
export function toFraction(x: number, maxDenominator = 100000): Fraction | null {
  if (!Number.isFinite(x)) return null;
  if (Number.isInteger(x)) return { n: x, d: 1 };
  const sign = x < 0 ? -1 : 1;
  const value = Math.abs(x);

  // Continued fraction expansion.
  let h1 = 1;
  let h0 = 0;
  let k1 = 0;
  let k0 = 1;
  let b = value;
  for (let i = 0; i < 40; i++) {
    const a = Math.floor(b);
    const h2 = a * h1 + h0;
    const k2 = a * k1 + k0;
    if (k2 > maxDenominator) break;
    h0 = h1;
    h1 = h2;
    k0 = k1;
    k1 = k2;
    if (Math.abs(value - h1 / k1) <= 1e-15 * value) break;
    const frac = b - a;
    if (frac < 1e-15) break;
    b = 1 / frac;
  }
  if (k1 === 0) return null;
  return { n: sign * h1, d: k1 };
}

interface Known {
  label: string;
  value: number;
}

const KNOWNS: Known[] = [
  { label: "π", value: Math.PI },
  { label: "2π", value: 2 * Math.PI },
  { label: "π/2", value: Math.PI / 2 },
  { label: "π/3", value: Math.PI / 3 },
  { label: "π/4", value: Math.PI / 4 },
  { label: "π/6", value: Math.PI / 6 },
  { label: "3π/2", value: (3 * Math.PI) / 2 },
  { label: "e", value: Math.E },
  { label: "1/e", value: 1 / Math.E },
  { label: "√2", value: Math.SQRT2 },
  { label: "√3", value: Math.sqrt(3) },
  { label: "√5", value: Math.sqrt(5) },
  { label: "√2/2", value: Math.SQRT1_2 },
  { label: "√3/2", value: Math.sqrt(3) / 2 },
  { label: "√3/3", value: 1 / Math.sqrt(3) },
  { label: "ln 2", value: Math.LN2 },
  { label: "ln 10", value: Math.LN10 },
  { label: "log₁₀ 2", value: Math.LOG10E * Math.LN2 },
  { label: "φ", value: (1 + Math.sqrt(5)) / 2 },
  { label: "γ (Euler)", value: 0.5772156649015329 }
];

/** Recognises simple rational multiples of π (π/6 … 12π) and common constants. */
export function exactForm(x: number): string | null {
  if (!Number.isFinite(x) || x === 0) return null;
  const tol = 1e-13 * Math.max(1, Math.abs(x));

  const piFraction = toFraction(x / Math.PI, 24);
  if (piFraction && Math.abs(x - (piFraction.n / piFraction.d) * Math.PI) <= tol) {
    const { n, d } = piFraction;
    if (n === 0) return null;
    const num = Math.abs(n) === 1 ? "π" : `${Math.abs(n)}π`;
    const sign = n < 0 ? "-" : "";
    return d === 1 ? `${sign}${num}` : `${sign}${num}/${d}`;
  }

  for (const k of KNOWNS) {
    if (Math.abs(x - k.value) <= tol) return k.label;
    if (Math.abs(x + k.value) <= tol) return `-${k.label}`;
  }

  const f = toFraction(x, 10000);
  if (f && Math.abs(x - f.n / f.d) <= tol) {
    return f.d === 1 ? String(f.n) : `${f.n}/${f.d}`;
  }
  return null;
}
