// Complex arithmetic. Every value in the calculator is a complex number so that
// sqrt(-4), ln(-1) and the inverse trig functions stay defined and honest.

export interface Cx {
  re: number;
  im: number;
}

export const cx = (re: number, im = 0): Cx => ({ re, im });

export const ZERO: Cx = { re: 0, im: 0 };
export const ONE: Cx = { re: 1, im: 0 };
export const I: Cx = { re: 0, im: 1 };

export const add = (a: Cx, b: Cx): Cx => ({ re: a.re + b.re, im: a.im + b.im });
export const sub = (a: Cx, b: Cx): Cx => ({ re: a.re - b.re, im: a.im - b.im });
// Negative zero is normalised away: -0i would otherwise flip arg(-1) to -π.
export const neg = (a: Cx): Cx => ({ re: a.re === 0 ? 0 : -a.re, im: a.im === 0 ? 0 : -a.im });
export const conj = (a: Cx): Cx => ({ re: a.re, im: -a.im });
export const scale = (a: Cx, k: number): Cx => ({ re: a.re * k, im: a.im * k });

export const mul = (a: Cx, b: Cx): Cx => ({
  re: a.re * b.re - a.im * b.im,
  im: a.re * b.im + a.im * b.re
});

export const div = (a: Cx, b: Cx): Cx => {
  const d = b.re * b.re + b.im * b.im;
  // Dividing by 0 + 0i has no value; a signed Infinity that depends on the
  // numerator would look like a result, so report it as undefined instead.
  if (d === 0) return { re: NaN, im: NaN };
  return { re: (a.re * b.re + a.im * b.im) / d, im: (a.im * b.re - a.re * b.im) / d };
};

export const abs = (a: Cx): number => Math.hypot(a.re, a.im);
export const arg = (a: Cx): number => Math.atan2(a.im === 0 ? 0 : a.im, a.re === 0 ? 0 : a.re);
export const isReal = (a: Cx): boolean => a.im === 0;

export const exp = (a: Cx): Cx => {
  const m = Math.exp(a.re);
  return { re: m * Math.cos(a.im), im: m * Math.sin(a.im) };
};

export const ln = (a: Cx): Cx => ({ re: Math.log(abs(a)), im: arg(a) });

export const sqrt = (a: Cx): Cx => {
  if (a.im === 0) {
    if (a.re >= 0) return { re: a.re === 0 ? 0 : Math.sqrt(a.re), im: 0 };
    return { re: 0, im: Math.sqrt(-a.re) };
  }
  const r = abs(a);
  const t = Math.sqrt((r + a.re) / 2);
  if (t === 0) return { re: 0, im: Math.sqrt((r - a.re) / 2) * (a.im < 0 ? -1 : 1) };
  return { re: t, im: a.im / (2 * t) };
};

const LN10 = Math.LN10;
const LN2 = Math.LN2;

export const log10 = (a: Cx): Cx => scale(ln(a), 1 / LN10);
export const log2 = (a: Cx): Cx => scale(ln(a), 1 / LN2);

export const pow = (base: Cx, exponent: Cx): Cx => {
  // Real base/exponent pairs go through Math.pow so 8^(1/3) and 2^-3 stay exact.
  if (base.im === 0 && exponent.im === 0) {
    if (base.re > 0) return { re: Math.pow(base.re, exponent.re), im: 0 };
    if (base.re === 0) {
      if (exponent.re === 0) return ONE;
      if (exponent.re > 0) return ZERO;
      return { re: Infinity, im: 0 };
    }
    // Negative base with an integer exponent stays on the real line.
    if (Number.isInteger(exponent.re)) {
      const r = Math.pow(Math.abs(base.re), exponent.re);
      return { re: exponent.re % 2 === 0 ? r : -r, im: 0 };
    }
  }
  if (base.re === 0 && base.im === 0) return exponent.re > 0 ? ZERO : { re: NaN, im: NaN };
  return exp(mul(exponent, ln(base)));
};

export const sin = (a: Cx): Cx => {
  if (a.im === 0) return { re: Math.sin(a.re), im: 0 };
  return {
    re: Math.sin(a.re) * Math.cosh(a.im),
    im: Math.cos(a.re) * Math.sinh(a.im)
  };
};

export const cos = (a: Cx): Cx => {
  if (a.im === 0) return { re: Math.cos(a.re), im: 0 };
  return {
    re: Math.cos(a.re) * Math.cosh(a.im),
    im: -Math.sin(a.re) * Math.sinh(a.im)
  };
};

export const tan = (a: Cx): Cx => div(sin(a), cos(a));

export const sinh = (a: Cx): Cx => {
  if (a.im === 0) return { re: Math.sinh(a.re), im: 0 };
  return {
    re: Math.sinh(a.re) * Math.cos(a.im),
    im: Math.cosh(a.re) * Math.sin(a.im)
  };
};

export const cosh = (a: Cx): Cx => {
  if (a.im === 0) return { re: Math.cosh(a.re), im: 0 };
  return {
    re: Math.cosh(a.re) * Math.cos(a.im),
    im: Math.sinh(a.re) * Math.sin(a.im)
  };
};

export const tanh = (a: Cx): Cx => div(sinh(a), cosh(a));

export const asin = (a: Cx): Cx => {
  if (a.im === 0 && Math.abs(a.re) <= 1) return { re: Math.asin(a.re), im: 0 };
  // -i ln(iz + sqrt(1 - z^2))
  const iz = mul(I, a);
  const root = sqrt(sub(ONE, mul(a, a)));
  const l = ln(add(iz, root));
  return { re: l.im, im: -l.re };
};

export const acos = (a: Cx): Cx => {
  if (a.im === 0 && Math.abs(a.re) <= 1) return { re: Math.acos(a.re), im: 0 };
  return sub(cx(Math.PI / 2), asin(a));
};

export const atan = (a: Cx): Cx => {
  if (a.im === 0) return { re: Math.atan(a.re), im: 0 };
  // (-i/2) ln((1 + iz) / (1 - iz))
  const iz = mul(I, a);
  const l = ln(div(add(ONE, iz), sub(ONE, iz)));
  return { re: l.im / 2, im: -l.re / 2 };
};

export const asinh = (a: Cx): Cx => ln(add(a, sqrt(add(mul(a, a), ONE))));
export const acosh = (a: Cx): Cx => ln(add(a, sqrt(mul(add(a, ONE), sub(a, ONE)))));
export const atanh = (a: Cx): Cx => scale(ln(div(add(ONE, a), sub(ONE, a))), 0.5);

/** Equal within a relative tolerance — used to snap numerical dust to zero. */
export const nearlyEqual = (a: number, b: number, tol = 1e-12): boolean =>
  Math.abs(a - b) <= tol * Math.max(1, Math.abs(a), Math.abs(b));
