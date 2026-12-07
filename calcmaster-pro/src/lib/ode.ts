// First-order ODE solving with classic RK4 plus a slope-field sampler for the
// graph panel. Every entry point validates user input and returns an error
// instead of throwing, because the values come straight from text fields.

export type OdeFunction = (x: number, y: number) => number;

export interface OdePoint {
  x: number;
  y: number;
}

export interface OdeSolution {
  samples: OdePoint[];
  steps: number;
  finished: boolean;
  error?: string;
}

export interface SlopeSegment {
  x: number;
  y: number;
  /** World-space half-arrow, measured in view units. */
  dx: number;
  dy: number;
  /** Unit direction in screen space (y positive downwards), for canvas strokes. */
  px: number;
  py: number;
}

export interface SlopeField {
  segments: SlopeSegment[];
  columns: number;
  rows: number;
  skipped: number;
}

/** A tiny step size must fail fast, not freeze the UI for minutes. */
export const MAX_ODE_STEPS = 200_000;

/** One classic fourth-order Runge–Kutta step. */
export function rk4Step(f: OdeFunction, x: number, y: number, h: number): number {
  const k1 = f(x, y);
  const k2 = f(x + h / 2, y + (h * k1) / 2);
  const k3 = f(x + h / 2, y + (h * k2) / 2);
  const k4 = f(x + h, y + h * k3);
  return y + (h / 6) * (k1 + 2 * k2 + 2 * k3 + k4);
}

/**
 * Integrates y' = f(x, y) from x0 to xEnd with fixed step h. h may be larger
 * than the distance to xEnd; the last step is shortened so the interval is
 * covered exactly.
 */
export function solveRk4(
  f: OdeFunction,
  x0: number,
  y0: number,
  xEnd: number,
  h: number,
  onSample?: (point: OdePoint) => void
): OdeSolution {
  if (!Number.isFinite(x0) || !Number.isFinite(xEnd) || !Number.isFinite(y0)) {
    return {
      samples: [],
      steps: 0,
      finished: false,
      error: "The start point and the end point must be finite numbers."
    };
  }
  if (!(h > 0) || !Number.isFinite(h)) {
    return { samples: [], steps: 0, finished: false, error: "The step size h must be a positive number." };
  }
  if (xEnd === x0) {
    return { samples: [{ x: x0, y: y0 }], steps: 0, finished: true };
  }

  const direction = Math.sign(xEnd - x0);
  const planned = Math.ceil(Math.abs(xEnd - x0) / h);
  if (planned > MAX_ODE_STEPS) {
    return {
      samples: [],
      steps: 0,
      finished: false,
      error: `That step size needs ${planned.toLocaleString()} steps; the limit is ${MAX_ODE_STEPS.toLocaleString()}. Increase h.`
    };
  }

  const samples: OdePoint[] = [{ x: x0, y: y0 }];
  onSample?.({ x: x0, y: y0 });
  let x = x0;
  let y = y0;

  for (let step = 0; step < planned; step++) {
    const size = Math.min(h, Math.abs(xEnd - x)) * direction;
    const next = rk4Step(f, x, y, size);
    if (!Number.isFinite(next)) {
      return {
        samples,
        steps: step,
        finished: false,
        error: `The solution left the finite range near x = ${x.toFixed(6)}; y' = f(x, y) has a pole or is undefined there.`
      };
    }
    x += size;
    y = next;
    samples.push({ x, y });
    onSample?.({ x, y });
  }

  return { samples, steps: planned, finished: true };
}

/**
 * Samples a grid of direction indicators. Undefined slopes (NaN, poles) are
 * skipped and counted so the caller can report coverage.
 */
export function slopeField(
  f: OdeFunction,
  view: { xMin: number; xMax: number; yMin: number; yMax: number },
  columns = 24,
  rows = 16
): SlopeField {
  const cols = Math.max(2, Math.min(80, Math.round(columns)));
  const gridRows = Math.max(2, Math.min(60, Math.round(rows)));
  const xSpan = view.xMax - view.xMin;
  const ySpan = view.yMax - view.yMin;
  if (!(xSpan > 0) || !(ySpan > 0) || !Number.isFinite(xSpan) || !Number.isFinite(ySpan)) {
    return { segments: [], columns: cols, rows: gridRows, skipped: 0 };
  }

  const cellX = xSpan / cols;
  const cellY = ySpan / gridRows;
  const segments: SlopeSegment[] = [];
  let skipped = 0;

  for (let j = 0; j <= gridRows; j++) {
    const y = view.yMin + (ySpan * j) / gridRows;
    for (let i = 0; i <= cols; i++) {
      const x = view.xMin + (xSpan * i) / cols;
      const slope = f(x, y);
      if (!Number.isFinite(slope)) {
        skipped += 1;
        continue;
      }
      const norm = Math.hypot(1, slope);
      if (!Number.isFinite(norm) || norm === 0) {
        skipped += 1;
        continue;
      }
      const ux = 1 / norm;
      const uy = slope / norm;
      // Screen-space direction: world units are unequal on screen because the
      // viewport is not square, so scale each axis by its cell size.
      const screen = Math.hypot(ux * cellX, uy * cellY) || 1;
      segments.push({
        x,
        y,
        dx: ux * cellX * 0.42,
        dy: uy * cellY * 0.42,
        px: (ux * cellX) / screen,
        py: -(uy * cellY) / screen
      });
    }
  }

  return { segments, columns: cols, rows: gridRows, skipped };
}
