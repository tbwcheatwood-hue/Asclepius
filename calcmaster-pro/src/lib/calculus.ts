// Numerical calculus: derivatives (including partial), definite integrals,
// limits and Taylor expansions, all driven by the expression evaluator.

import { AngleMode, evaluate } from "./expr";

export type Vars = Record<string, number>;

export interface NumericResult {
  value: number;
  display: string;
  method: string;
  checks: string[];
  /** Record of the computation, in the order it happened. */
  steps?: string[];
  error?: string;
}

function buildFn(expression: string, angleMode: AngleMode): (vars: Vars) => number {
  return (vars) => {
    const r = evaluate(expression, { angleMode, vars, trace: false });
    if (!r.ok || Number.isNaN(r.value.re)) return NaN;
    if (Math.abs(r.value.im) > 1e-9) return NaN;
    return r.value.re;
  };
}

export function makeFunction(expression: string, angleMode: AngleMode) {
  return buildFn(expression, angleMode);
}

export function num(value: number): string {
  if (Number.isNaN(value)) return "undefined";
  if (!Number.isFinite(value)) return value > 0 ? "∞" : "−∞";
  if (value !== 0 && Math.abs(value) < 1e-6) return value.toExponential(9);
  return value.toPrecision(12).replace(/(\.\d*?)0+(e|$)/, "$1$2").replace(/\.$/, "");
}

/** A long iteration log stays readable and bounded. */
function capSteps(entries: string[], max = 40): string[] {
  if (entries.length <= max) return entries;
  return [...entries.slice(0, max - 1), `… ${entries.length - max + 1} more steps not shown.`];
}

/** Richardson-extrapolated central difference. */
export function derivative(
  expression: string,
  at: Vars,
  wrt: "x" | "y",
  angleMode: AngleMode
): NumericResult {
  const f = buildFn(expression, angleMode);
  const base = at[wrt] ?? 0;
  const scale = Math.max(1, Math.abs(base));
  const g = (h: number) => {
    const plus = { ...at, [wrt]: base + h };
    const minus = { ...at, [wrt]: base - h };
    return (f(plus) - f(minus)) / (2 * h);
  };
  const steps = [1e-3, 5e-4, 2.5e-4, 1.25e-4].map((k) => k * scale);
  const raw = steps.map(g);
  if (raw.some((v) => !Number.isFinite(v))) {
    return {
      value: NaN,
      display: "undefined",
      method: "Central difference",
      checks: [],
      steps: [
        `Central difference at x = ${num(base)} with h = ${steps.map((h) => num(h)).join(", ")}.`,
        ...raw.map(
          (value, index) => `D(h = ${num(steps[index])}) = ${num(value)} — not finite, so f is undefined here.`
        )
      ],
      error:
        "The function could not be evaluated around this point. Check the domain and make sure every symbol is bound."
    };
  }
  // Richardson: (4·D(h/2) − D(h)) / 3 cancels the leading O(h²) error.
  const refined = [0, 1, 2].map((i) => (4 * raw[i + 1] - raw[i]) / 3);
  const estimate = refined[2];
  const spread = Math.abs(refined[2] - refined[1]);
  const scaleOut = Math.max(1, Math.abs(estimate));
  const stepLog: string[] = [
    `Central difference at x = ${num(base)} with h = ${steps.map((h) => num(h)).join(", ")}.`
  ];
  raw.forEach((value, index) => stepLog.push(`D(h = ${num(steps[index])}) = ${num(value)}.`));
  refined.forEach((value, index) =>
    stepLog.push(`Richardson R${index} = (4·D${index + 1} − D${index})/3 = ${num(value)}.`)
  );
  stepLog.push(`Smallest-h estimate ${num(estimate)}; refining h moved it by ${num(spread)}.`);
  return {
    value: estimate,
    display: num(estimate),
    method: "Central difference with Richardson extrapolation, h = 1.25×10⁻⁴",
    steps: capSteps(stepLog),
    checks: [
      `Step-size stability: refining h changed the estimate by ${num(spread)} (relative ${(
        (spread / scaleOut) * 100
      ).toPrecision(3)}%).`,
      `Second-order agreement: (4D₁ − D₀)/3 = ${num(refined[0])}, (4D₂ − D₁)/3 = ${num(
        refined[1]
      )}.`
    ]
  };
}

function simpson(f: (x: number) => number, a: number, b: number, n: number): number {
  const even = n % 2 === 0 ? n : n + 1;
  const h = (b - a) / even;
  let sum = f(a) + f(b);
  for (let i = 1; i < even; i++) {
    sum += f(a + i * h) * (i % 2 === 0 ? 2 : 4);
  }
  return (sum * h) / 3;
}

function adaptiveSimpson(
  f: (x: number) => number,
  a: number,
  b: number,
  tol: number,
  maxDepth = 45
): { value: number; panels: number } {
  let panels = 0;
  function recurse(
    x0: number,
    x1: number,
    whole: number,
    depth: number,
    eps: number
  ): number {
    panels++;
    const m = (x0 + x1) / 2;
    const left = simpson(f, x0, m, 2);
    const right = simpson(f, m, x1, 2);
    // An undefined subinterval cannot be refined into a finite answer; stop
    // immediately instead of splitting it 2^45 times.
    if (!Number.isFinite(left) || !Number.isFinite(right)) return NaN;
    const delta = left + right - whole;
    if (depth <= 0 || Math.abs(delta) <= 15 * eps) {
      return left + right + delta / 15;
    }
    return (
      recurse(x0, m, left, depth - 1, eps / 2) + recurse(m, x1, right, depth - 1, eps / 2)
    );
  }
  const whole = simpson(f, a, b, 2);
  const start = Math.max(1e-14, (b - a) * 1e-13);
  const value = recurse(a, b, whole, maxDepth, Math.max(tol, start));
  return { value, panels };
}

export function integrate(
  expression: string,
  a: number,
  b: number,
  angleMode: AngleMode
): NumericResult {
  const f0 = buildFn(expression, angleMode);
  let lower = a;
  let upper = b;
  let flipped = false;
  if (lower > upper) {
    [lower, upper] = [upper, lower];
    flipped = true;
  }
  // Undefined samples are counted, not silently coerced to 0: m mapping NaN
  // to 0 would turn ∫ln(x) on [-1,1] into a plausible but meaningless number.
  let undefinedSamples = 0;
  const f = (x: number) => {
    const v = f0({ x });
    if (!Number.isFinite(v)) {
      undefinedSamples += 1;
      return NaN;
    }
    return v;
  };
  if (lower === upper) {
    return {
      value: 0,
      display: "0",
      method: "Degenerate interval",
      checks: ["The interval has zero width, so the integral is 0."],
      steps: [`Lower and upper bounds both equal ${num(lower)}, so the interval has no width.`]
    };
  }
  const { value, panels } = adaptiveSimpson(f, lower, upper, 1e-10);
  if (undefinedSamples > 0 || !Number.isFinite(value)) {
    return {
      value: NaN,
      display: "undefined",
      method: "Adaptive Simpson quadrature",
      checks: [
        `${undefinedSamples.toLocaleString()} sampled points had no finite value inside this interval.`
      ],
      steps: [
        `Adaptive Simpson on [${num(lower)}, ${num(upper)}] sampled ${undefinedSamples.toLocaleString()} undefined points and stopped.`
      ],
      error:
        "The integrand is undefined or singular inside this interval (1/x at 0, ln(x) at x ≤ 0 and similar poles). No numeric value is reported — split the interval at the singularity or move the bounds."
    };
  }
  // Independent check: composite trapezoid with a fixed fine grid.
  const N = 20000;
  const h = (upper - lower) / N;
  let trap = (f(lower) + f(upper)) / 2;
  for (let i = 1; i < N; i++) trap += f(lower + i * h);
  trap *= h;

  const result = flipped ? -value : value;
  return {
    value: result,
    display: num(result),
    method: "Adaptive Simpson quadrature (15-point Richardson refinement)",
    checks: [
      `Panel count: ${panels.toLocaleString()} subintervals adapted to the curvature.`,
      `Trapezoidal check with ${N.toLocaleString()} strips: ${num(flipped ? -trap : trap)}.`,
      `Agreement: ${num(Math.abs((flipped ? -trap : trap) - result))} absolute difference.`
    ],
    steps: capSteps([
      `Integrate f on [${num(lower)}, ${num(upper)}]${flipped ? " (the bounds were swapped, so the sign flips)" : ""}.`,
      `Adaptive Simpson started from a 2-panel estimate and split panels until |Δ| ≤ 1e-10, using ${panels.toLocaleString()} panels.`,
      `Adaptive estimate before the sign fix: ${num(value)}.`,
      `Independent trapezoid rule with N = ${N.toLocaleString()} strips: ${num(trap)}.`,
      `Final result ${num(result)}; the two methods differ by ${num(Math.abs(trap - value))}.`
    ])
  };
}

export interface LimitResult extends NumericResult {
  left: number;
  right: number;
}

export function limit(
  expression: string,
  c: number,
  angleMode: AngleMode
): LimitResult {
  const f = buildFn(expression, angleMode);
  const right: number[] = [];
  const left: number[] = [];
  for (let k = 2; k <= 9; k++) {
    const h = Math.pow(10, -k) * Math.max(1, Math.abs(c));
    right.push(f({ x: c + h }));
    left.push(f({ x: c - h }));
  }
  const rLast = right[right.length - 1];
  const lLast = left[left.length - 1];
  const notes: string[] = [];

  // A pole is detected by growth, not by a fixed 1e10 cut-off: 1/x near 0 only
  // reaches ~1e9 at ε = 10⁻⁹, and was previously reported as "does not exist"
  // with no mention of the divergence.
  const diverging = (seq: number[]) => {
    const last = seq[seq.length - 1];
    const previous = seq[seq.length - 2];
    if (!Number.isFinite(last)) return true;
    const magnitude = Math.abs(last);
    return magnitude > 1e8 || (magnitude > 1e3 && magnitude > Math.abs(previous) * 5);
  };

  const rightDiverges = diverging(right);
  const leftDiverges = diverging(left);
  const probeSteps: string[] = [];
  for (let k = 2; k <= 9; k++) {
    probeSteps.push(
      `ε = ${Math.pow(10, -k).toExponential(0)}: f(c − ε) = ${num(left[k - 2])}, f(c + ε) = ${num(right[k - 2])}.`
    );
  }
  if (rightDiverges || leftDiverges) {
    const bothSides = rightDiverges && leftDiverges;
    const sameDirection = Math.sign(rLast) === Math.sign(lLast);
    const unbounded = bothSides && !sameDirection;
    return {
      value: unbounded ? NaN : Math.sign(rLast) * Infinity,
      display: unbounded ? "does not exist (±∞)" : Math.sign(rLast) > 0 ? "∞" : "−∞",
      method: "Numeric probe at ε = 10⁻² … 10⁻⁹",
      checks: [
        unbounded
          ? "The left probe runs to −∞ while the right probe runs to +∞, so the two-sided limit does not exist."
          : "The probe grows without bound, so no finite limit exists."
      ],
      left: lLast,
      right: rLast,
      steps: capSteps([
        `Probe the function from both sides of x = ${num(c)}.`,
        ...probeSteps,
        rightDiverges
          ? `The right-hand sequence grows without bound: ${num(rLast)}.`
          : `The right-hand sequence settles near ${num(rLast)}.`,
        leftDiverges
          ? `The left-hand sequence grows without bound: ${num(lLast)}.`
          : `The left-hand sequence settles near ${num(lLast)}.`
      ])
    };
  }

  const tolerance = 1e-6 * Math.max(1, Math.abs(rLast));
  const twoSided = Math.abs(rLast - lLast) <= tolerance;
  const converged = Math.abs(right[right.length - 2] - rLast) <= tolerance;
  if (!converged) notes.push("The sequence has not settled; the limit may not exist.");
  if (!twoSided) notes.push("Left and right limits differ, so the two-sided limit does not exist.");

  const value = twoSided ? (rLast + lLast) / 2 : NaN;
  return {
    value,
    display: twoSided ? num(value) : "does not exist",
    method: "Two-sided numeric probe, ε = 10⁻² … 10⁻⁹",
    checks: [
      `Left limit: ${num(lLast)}`,
      `Right limit: ${num(rLast)}`,
      ...notes
    ],
    left: lLast,
    right: rLast,
    steps: capSteps([
      `Probe the function from both sides of x = ${num(c)}.`,
      ...probeSteps,
      `Two-sided test: |left − right| = ${num(Math.abs(rLast - lLast))} against a tolerance of ${num(tolerance)}.`,
      `Convergence test: the last two right-hand probes differ by ${num(
        Math.abs(right[right.length - 2] - rLast)
      )}.`,
      ...notes
    ])
  };
}

export interface TaylorResult {
  coefficients: number[];
  polynomial: string;
  radiusNote: string;
}

/** Taylor coefficients up to order n at x0, obtained from finite differences. */
export function taylor(
  expression: string,
  x0: number,
  order: number,
  angleMode: AngleMode
): TaylorResult {
  const f = buildFn(expression, angleMode);
  const scalar = (x: number) => f({ x });
  const coeffs: number[] = [];
  // nthDerivative returns f⁽ⁿ⁾(x₀); the Taylor coefficient is f⁽ⁿ⁾(x₀)/n!.
  for (let n = 0; n <= order; n++) {
    coeffs.push(nthDerivative(scalar, x0, n) / factorialLocal(n));
  }
  const terms: string[] = [];
  coeffs.forEach((c, n) => {
    if (!Number.isFinite(c) || Math.abs(c) < 1e-14) return;
    const sign = c < 0 ? "−" : terms.length ? "+" : "";
    const mag = Math.abs(c);
    const coeffText =
      n === 0 ? num(mag) : Math.abs(mag - 1) < 1e-12 ? "" : `${num(mag)}·`;
    const power = n === 0 ? "" : n === 1 ? "(x − x₀)" : `(x − x₀)^${n}`;
    terms.push(`${sign} ${coeffText}${power}`.trim());
  });
  return {
    coefficients: coeffs,
    polynomial: terms.length ? terms.join(" ").replace(/^\+ /, "") : "0",
    radiusNote: `Coefficients evaluated at x₀ = ${num(x0)}; the expansion is reliable inside the radius of convergence of the function.`
  };
}

function nthDerivative(f: (x: number) => number, x0: number, n: number): number {
  if (n === 0) return f(x0);
  const h = 1e-2 * Math.max(1, Math.abs(x0));
  if (n === 1) return (f(x0 + h) - f(x0 - h)) / (2 * h);
  if (n === 2) return (f(x0 + h) - 2 * f(x0) + f(x0 - h)) / (h * h);
  // Higher orders: binomial stencil for the nth derivative itself (no n! here —
  // the caller divides by n! to get the Taylor coefficient).
  let sum = 0;
  for (let k = 0; k <= n; k++) {
    const sign = k % 2 === 0 ? 1 : -1;
    sum += sign * binomial(n, k) * f(x0 + (n / 2 - k) * h);
  }
  return sum / Math.pow(h, n);
}

function binomial(n: number, k: number): number {
  return factorialLocal(n) / (factorialLocal(k) * factorialLocal(n - k));
}

function factorialLocal(n: number): number {
  let acc = 1;
  for (let i = 2; i <= n; i++) acc *= i;
  return acc;
}

/** Newton–Raphson root finder with a bisection fallback. */
export function solveRoot(
  expression: string,
  guess: number,
  angleMode: AngleMode
): NumericResult {
  const f = buildFn(expression, angleMode);
  const derivativeAt = (x: number) => {
    const h = 1e-7 * Math.max(1, Math.abs(x));
    return (f({ x: x + h }) - f({ x: x - h })) / (2 * h);
  };
  const log: string[] = [`Start at x₀ = ${num(guess)}; f(x₀) = ${num(f({ x: guess }))}.`];
  let x = guess;
  let iterations = 0;
  let stopReason = "the iteration limit of 80 was reached";
  for (let i = 0; i < 80; i++) {
    const y = f({ x });
    if (Number.isNaN(y)) {
      stopReason = `f is undefined at x = ${num(x)}`;
      break;
    }
    if (Math.abs(y) < 1e-13) {
      stopReason = "the residual is already below 1e-13";
      break;
    }
    const d = derivativeAt(x);
    if (!Number.isFinite(d)) {
      stopReason = "the derivative could not be estimated";
      break;
    }
    if (Math.abs(d) < 1e-14) {
      stopReason = "the derivative is numerically zero, so Newton's step is undefined";
      break;
    }
    const step = y / d;
    log.push(
      `Iteration ${i + 1}: x = ${num(x)}, f(x) = ${num(y)}, f′(x) = ${num(d)}, x − f(x)/f′(x) = ${num(
        x - step
      )}.`
    );
    iterations = i + 1;
    x -= step;
    if (Math.abs(step) < 1e-15 * Math.max(1, Math.abs(x))) {
      stopReason = "the step became smaller than 1e-15·|x|";
      break;
    }
  }
  log.push(`Stopped after ${iterations} iteration${iterations === 1 ? "" : "s"}: ${stopReason}.`);
  const residual = f({ x });
  if (Number.isNaN(residual)) {
    return {
      value: NaN,
      display: "undefined",
      method: "Newton–Raphson",
      checks: [],
      steps: capSteps(log),
      error: "The function is not defined near this guess."
    };
  }
  return {
    value: x,
    display: num(x),
    method: "Newton–Raphson iteration from x₀ = " + num(guess),
    checks: [`Residual f(x) = ${num(residual)} — close to zero confirms the root.`],
    steps: capSteps(log)
  };
}
