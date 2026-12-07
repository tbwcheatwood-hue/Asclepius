// Numerical calculus workspace: derivatives, integrals, limits, Taylor series,
// roots, a step-by-step drawer for each method, and an RK4 ODE solver.

import { useState } from "react";
import type { AngleMode } from "../lib/expr";
import {
  NumericResult,
  TaylorResult,
  derivative,
  integrate,
  limit,
  makeFunction,
  solveRoot,
  taylor
} from "../lib/calculus";
import { solveRk4, type OdePoint, type OdeSolution } from "../lib/ode";
import { MathDisplay } from "./MathDisplay";
import { Card, Field, Note } from "./ui";

interface Entry {
  id: number;
  title: string;
  result: NumericResult;
  series?: TaylorResult;
}

let entryId = 0;

const ODE_PREVIEW_WIDTH = 320;
const ODE_PREVIEW_HEIGHT = 150;
const ODE_TABLE_ROWS = 20;

/** Bounds and an SVG polyline for the computed solution samples. */
function odePreview(samples: OdePoint[]) {
  if (samples.length < 2) return null;
  let xMin = samples[0].x;
  let xMax = samples[0].x;
  let yMin = samples[0].y;
  let yMax = samples[0].y;
  for (const point of samples) {
    if (point.x < xMin) xMin = point.x;
    if (point.x > xMax) xMax = point.x;
    if (point.y < yMin) yMin = point.y;
    if (point.y > yMax) yMax = point.y;
  }
  const pad = 10;
  const spanX = xMax - xMin || 1;
  const spanY = yMax - yMin || 1;
  const points = samples
    .map((point) => {
      const sx = pad + ((point.x - xMin) / spanX) * (ODE_PREVIEW_WIDTH - 2 * pad);
      const sy = ODE_PREVIEW_HEIGHT - pad - ((point.y - yMin) / spanY) * (ODE_PREVIEW_HEIGHT - 2 * pad);
      return `${sx.toFixed(2)},${sy.toFixed(2)}`;
    })
    .join(" ");
  return { points, xMin, xMax, yMin, yMax };
}

export function CalculusPanel({ angleMode }: { angleMode: AngleMode }) {
  const [expression, setExpression] = useState("sin(x)/x");
  const [a, setA] = useState(0);
  const [b, setB] = useState(3.141592653589793);
  const [y, setY] = useState(1);
  const [order, setOrder] = useState(6);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState("");

  const [odeExpression, setOdeExpression] = useState("x + y");
  const [odeX0, setOdeX0] = useState(0);
  const [odeY0, setOdeY0] = useState(1);
  const [odeEnd, setOdeEnd] = useState(2);
  const [odeH, setOdeH] = useState(0.1);
  const [ode, setOde] = useState<OdeSolution | null>(null);
  const [odeProblem, setOdeProblem] = useState("");

  const push = (title: string, result: NumericResult) => {
    setEntries((current) => [{ id: ++entryId, title, result }, ...current].slice(0, 8));
  };

  const guard = (label: string, fn: () => void) => {
    try {
      setError("");
      fn();
    } catch (err) {
      setError(`${label}: ${err instanceof Error ? err.message : "could not evaluate"}`);
    }
  };

  const runOde = () => {
    setOdeProblem("");
    if (![odeX0, odeY0, odeEnd, odeH].every((value) => Number.isFinite(value))) {
      setOde(null);
      setOdeProblem("x₀, y₀, x end and h must all be finite numbers.");
      return;
    }
    if (!(odeH > 0)) {
      setOde(null);
      setOdeProblem("The step size h must be greater than zero.");
      return;
    }
    if (odeEnd === odeX0) {
      setOde(null);
      setOdeProblem("The end point must be different from x₀.");
      return;
    }
    try {
      const slopeFromExpression = makeFunction(odeExpression, angleMode);
      const f = (x: number, y: number) => {
        const value = slopeFromExpression({ x, y });
        return Number.isFinite(value) ? value : NaN;
      };
      const solution = solveRk4(f, odeX0, odeY0, odeEnd, odeH);
      setOde(solution);
      if (solution.error) setOdeProblem(solution.error);
    } catch (err) {
      setOde(null);
      setOdeProblem(err instanceof Error ? err.message : "The slope function could not be evaluated.");
    }
  };

  const preview = ode ? odePreview(ode.samples) : null;
  const tableRows = ode
    ? ode.samples.filter(
        (_point, index) =>
          index % Math.max(1, Math.ceil(ode.samples.length / ODE_TABLE_ROWS)) === 0 ||
          index === ode.samples.length - 1
      )
    : [];

  return (
    <div className="panel">
      <div className="columns wide-left">
        <Card title="Function" hint="variables x and y are available">
          <label className="field">
            <span className="field-label">f(x) =</span>
            <input
              className="input"
              value={expression}
              onChange={(e) => setExpression(e.target.value)}
              spellCheck={false}
            />
          </label>

          <div style={{ marginTop: 8 }}>
            <MathDisplay source={expression} />
          </div>

          <div className="grid-fields" style={{ marginTop: 12 }}>
            <Field label="a (point / lower limit)">
              <input className="input" value={a} onChange={(e) => setA(Number(e.target.value))} />
            </Field>
            <Field label="b (upper limit)">
              <input className="input" value={b} onChange={(e) => setB(Number(e.target.value))} />
            </Field>
            <Field label="y (partial point)">
              <input className="input" value={y} onChange={(e) => setY(Number(e.target.value))} />
            </Field>
            <Field label="Taylor order">
              <input
                className="input"
                value={order}
                onChange={(e) => setOrder(Math.max(1, Math.min(8, Number(e.target.value))))}
              />
            </Field>
          </div>

          <div className="row" style={{ marginTop: 12 }}>
            <button
              className="btn btn-primary btn-sm"
              onClick={() => guard("Derivative", () => push(`d/dx at x = ${a}`, derivative(expression, { x: a }, "x", angleMode)))}
            >
              d/dx
            </button>
            <button
              className="btn btn-sm"
              onClick={() => guard("Partial derivative", () => push(`∂/∂y at y = ${y}`, derivative(expression, { x: a, y }, "y", angleMode)))}
            >
              ∂/∂y
            </button>
            <button
              className="btn btn-sm"
              onClick={() => guard("Integral", () => push(`∫ from ${a} to ${b}`, integrate(expression, a, b, angleMode)))}
            >
              ∫ dx
            </button>
            <button
              className="btn btn-sm"
              onClick={() => guard("Limit", () => push(`lim x → ${a}`, limit(expression, a, angleMode)))}
            >
              limit
            </button>
            <button
              className="btn btn-sm"
              onClick={() =>
                guard("Taylor series", () => {
                  const series = taylor(expression, a, order, angleMode);
                  setEntries((current) =>
                    [
                      {
                        id: ++entryId,
                        title: `Taylor series at ${a}`,
                        result: {
                          value: series.coefficients[0] ?? NaN,
                          display: series.polynomial,
                          method: `Expansion about x₀ = ${a}, order ${order}`,
                          checks: [series.radiusNote],
                          steps: [
                            `Coefficients use cₙ = f⁽ⁿ⁾(x₀)/n! for n = 0 … ${order}.`,
                            ...series.coefficients.map((c, n) => `c${n} = ${Number(c.toPrecision(10))}.`)
                          ]
                        },
                        series
                      },
                      ...current
                    ].slice(0, 8)
                  );
                })
              }
            >
              Taylor
            </button>
            <button
              className="btn btn-sm"
              onClick={() => guard("Root", () => push(`root near x = ${a}`, solveRoot(expression, a, angleMode)))}
            >
              find root
            </button>
          </div>

          {error ? (
            <div style={{ marginTop: 10 }}>
              <Note tone="danger">{error}</Note>
            </div>
          ) : null}
        </Card>

        <Card title="Method notes">
          <div className="stack small muted">
            <p style={{ margin: 0 }}>
              <strong>Derivative</strong> — central differences at four step sizes, combined with
              Richardson extrapolation to cancel the leading O(h²) truncation error.
            </p>
            <p style={{ margin: 0 }}>
              <strong>Integral</strong> — adaptive Simpson quadrature with recursive panel splitting,
              cross-checked against a 20 000-strip trapezoid rule.
            </p>
            <p style={{ margin: 0 }}>
              <strong>Limit</strong> — the function is probed from both sides at ε = 10⁻²…10⁻⁹; agreement
              of the left and right sequences is required before a two-sided limit is reported.
            </p>
            <p style={{ margin: 0 }}>
              <strong>Taylor</strong> — coefficients come from high-order finite differences of f at x₀,
              so treat them as numerical estimates, not exact algebra.
            </p>
            <p style={{ margin: 0 }}>
              <strong>Root</strong> — Newton–Raphson with a finite-difference Jacobian; a large residual
              means the iteration did not converge.
            </p>
          </div>
        </Card>
      </div>

      <Card title="Ordinary differential equation" hint="y′ = f(x, y), solved with classic RK4">
        <div className="grid-fields">
          <Field label="y′ = f(x, y)">
            <input
              className="input"
              value={odeExpression}
              onChange={(e) => setOdeExpression(e.target.value)}
              spellCheck={false}
            />
          </Field>
          <Field label="x₀">
            <input className="input" value={odeX0} onChange={(e) => setOdeX0(Number(e.target.value))} />
          </Field>
          <Field label="y(x₀)">
            <input className="input" value={odeY0} onChange={(e) => setOdeY0(Number(e.target.value))} />
          </Field>
          <Field label="x end">
            <input className="input" value={odeEnd} onChange={(e) => setOdeEnd(Number(e.target.value))} />
          </Field>
          <Field label="step h">
            <input className="input" value={odeH} onChange={(e) => setOdeH(Number(e.target.value))} />
          </Field>
        </div>

        <div className="row" style={{ marginTop: 12, alignItems: "center" }}>
          <button className="btn btn-primary btn-sm" onClick={runOde}>
            solve
          </button>
          <MathDisplay source={odeExpression} label="y′ =" />
          {ode && !ode.error ? (
            <span className="chip small">
              {ode.steps.toLocaleString()} steps · {ode.samples.length.toLocaleString()} samples
            </span>
          ) : null}
        </div>

        {odeProblem ? (
          <div style={{ marginTop: 10 }}>
            <Note tone="warn">{odeProblem}</Note>
          </div>
        ) : null}

        {ode && ode.samples.length > 0 ? (
          <div style={{ marginTop: 12 }}>
            {preview ? (
              <svg
                role="img"
                aria-label={`Solution curve on x ∈ [${preview.xMin}, ${preview.xMax}]`}
                viewBox={`0 0 ${ODE_PREVIEW_WIDTH} ${ODE_PREVIEW_HEIGHT}`}
                style={{
                  width: "100%",
                  maxWidth: 480,
                  height: "auto",
                  background: "var(--bg-sunken, rgba(0,0,0,0.15))",
                  borderRadius: 8
                }}
              >
                <polyline
                  points={preview.points}
                  fill="none"
                  stroke="var(--accent, #4ec9b0)"
                  strokeWidth={1.6}
                />
                <text x={8} y={14} fontSize={10} fill="currentColor" opacity={0.6}>
                  y( x ) from {preview.xMin.toFixed(4)} to {preview.xMax.toFixed(4)}
                </text>
              </svg>
            ) : (
              <p className="small muted" style={{ margin: 0 }}>
                A single point was computed, so there is no curve to draw.
              </p>
            )}

            <div className="matrix-out" style={{ marginTop: 10 }}>
              <table className="small" style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr>
                    <th style={{ textAlign: "left", padding: "2px 6px" }}>x</th>
                    <th style={{ textAlign: "left", padding: "2px 6px" }}>y</th>
                  </tr>
                </thead>
                <tbody>
                  {tableRows.map((point, index) => (
                    <tr key={`${point.x}-${index}`}>
                      <td style={{ padding: "2px 6px" }}>{point.x.toPrecision(8)}</td>
                      <td style={{ padding: "2px 6px" }}>{point.y.toPrecision(8)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="small muted" style={{ margin: "8px 0 0" }}>
              Showing {tableRows.length} of {ode.samples.length.toLocaleString()} samples.
              {ode.finished ? " The integration reached the end point." : " The integration stopped early."}
            </p>
          </div>
        ) : null}
      </Card>

      {entries.length === 0 ? (
        <Card>
          <p className="small muted" style={{ margin: 0 }}>
            Choose an operation to compute a result. Each answer keeps its method, verification
            notes and a step-by-step record so the reasoning stays visible.
          </p>
        </Card>
      ) : (
        entries.map((entry) => (
          <Card key={entry.id} title={entry.title} hint={entry.result.method}>
            <div className="result-hero" style={{ fontSize: 22 }}>
              {entry.result.display}
            </div>
            {entry.result.error ? (
              <div style={{ marginTop: 8 }}>
                <Note tone="warn">{entry.result.error}</Note>
              </div>
            ) : null}
            {entry.result.checks.length > 0 ? (
              <ul className="small muted" style={{ margin: "10px 0 0", paddingLeft: 18, lineHeight: 1.6 }}>
                {entry.result.checks.map((check) => (
                  <li key={check}>{check}</li>
                ))}
              </ul>
            ) : null}
            {entry.series ? (
              <>
                <div className="matrix-out" style={{ marginTop: 10 }}>
                  {entry.series.coefficients
                    .map((c, n) => `c${n} = ${Number(c.toPrecision(10))}`)
                    .join("   ")}
                </div>
                <div style={{ marginTop: 8 }}>
                  <MathDisplay source={entry.series.polynomial} label="p(x) =" />
                </div>
              </>
            ) : null}
            {entry.result.steps && entry.result.steps.length > 0 ? (
              <details style={{ marginTop: 10 }}>
                <summary className="small" style={{ cursor: "pointer", userSelect: "none" }}>
                  Steps ({entry.result.steps.length})
                </summary>
                <ol
                  className="small muted"
                  style={{ margin: "8px 0 0", paddingLeft: 18, lineHeight: 1.6 }}
                >
                  {entry.result.steps.map((step, index) => (
                    <li key={`${entry.id}-step-${index}`}>{step}</li>
                  ))}
                </ol>
              </details>
            ) : null}
          </Card>
        ))
      )}
    </div>
  );
}
