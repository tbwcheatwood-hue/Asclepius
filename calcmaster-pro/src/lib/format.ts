// Number and value formatting: fixed, scientific, fractions and exact constants.

import { Cx } from "./complex";
import { exactForm, toFraction } from "./exact";

export interface DisplayOptions {
  decimals: number; // digits after the decimal point
  notation: "auto" | "fixed" | "scientific";
}

export const DEFAULT_DISPLAY: DisplayOptions = { decimals: 6, notation: "auto" };

function fixed(x: number, decimals: number): string {
  const s = x.toFixed(decimals);
  if (!s.includes(".")) return s;
  return s.replace(/0+$/, "").replace(/\.$/, "");
}

export function formatNumber(x: number, opts: DisplayOptions = DEFAULT_DISPLAY): string {
  if (Number.isNaN(x)) return "undefined";
  if (!Number.isFinite(x)) return x > 0 ? "∞" : "−∞";
  if (x === 0) return "0";

  const magnitude = Math.abs(x);
  const useSci =
    opts.notation === "scientific" ||
    (opts.notation === "auto" && (magnitude >= 1e12 || magnitude < 1e-6));

  if (useSci) {
    const s = x.toExponential(Math.max(0, opts.decimals));
    const [mantissa, exponent] = s.split("e");
    const cleanMantissa = mantissa.replace(/0+$/, "").replace(/\.$/, "");
    return `${cleanMantissa} × 10^${Number(exponent)}`;
  }
  if (opts.notation === "fixed") return fixed(x, opts.decimals);
  if (magnitude >= 1e6) {
    const s = x.toExponential(Math.max(0, opts.decimals));
    const [mantissa, exponent] = s.split("e");
    return `${mantissa.replace(/0+$/, "").replace(/\.$/, "")} × 10^${Number(exponent)}`;
  }
  return fixed(x, opts.decimals);
}

export function formatComplex(z: Cx, opts: DisplayOptions = DEFAULT_DISPLAY): string {
  if (z.im === 0) return formatNumber(z.re, opts);
  const im = Math.abs(z.im);
  const imText = im === 1 ? "i" : `${formatNumber(im, opts)}i`;
  if (z.re === 0) return z.im < 0 ? `−${imText}` : imText;
  return `${formatNumber(z.re, opts)} ${z.im < 0 ? "−" : "+"} ${imText}`;
}

export interface ValueForms {
  primary: string;
  decimal: string;
  scientific: string;
  fraction: string | null;
  exact: string | null;
  polar: string | null;
}

/** Every representation of a value the UI offers. */
export function describeValue(z: Cx, opts: DisplayOptions = DEFAULT_DISPLAY): ValueForms {
  const primary = formatComplex(z, opts);
  const decimal = formatNumber(z.re, { ...opts, notation: "fixed" });
  const scientific =
    z.im === 0
      ? formatNumber(z.re, { ...opts, notation: "scientific" })
      : `${formatNumber(z.re, { ...opts, notation: "scientific" })} ${
          z.im < 0 ? "−" : "+"
        } ${formatNumber(Math.abs(z.im), { ...opts, notation: "scientific" })}i`;

  let fraction: string | null = null;
  let exact: string | null = null;
  let polar: string | null = null;

  if (z.im === 0) {
    // Only claim a fraction when a simple denominator reproduces the value.
    // Every double has some rational within 1e-16; those are not useful answers.
    const f = toFraction(z.re, 1000);
    if (f && f.d !== 1 && Math.abs(z.re - f.n / f.d) <= 1e-9) {
      fraction = `${f.n}/${f.d}`;
    }
    exact = exactForm(z.re);
  } else {
    const r = Math.hypot(z.re, z.im);
    const theta = Math.atan2(z.im, z.re);
    polar = `${formatNumber(r, opts)} ∠ ${formatNumber((theta * 180) / Math.PI, opts)}°`;
  }

  return { primary, decimal, scientific, fraction, exact, polar };
}

/** Compact input echo used in history rows: 1234567 → 1.234567 × 10^6 handled above. */
export function compact(value: string, max = 42): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}
