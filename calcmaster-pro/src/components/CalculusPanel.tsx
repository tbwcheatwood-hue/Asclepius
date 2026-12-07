// Numerical calculus workspace.

import { useState } from "react";
import type { AngleMode } from "../lib/expr";
import {
  NumericResult,
  TaylorResult,
  derivative,
  integrate,
  limit,
  solveRoot,
  taylor
} from "../lib/calculus";
import { Card, Field, Note } from "./ui";

interface Entry {
  id: number;
  title: string;
  result: NumericResult;
  series?: TaylorResult;
}

let entryId = 0;

export function CalculusPanel({ angleMode }: { angleMode: AngleMode }) {
  const [expression, setExpression] = useState("sin(x)/x");
  const [a, setA] = useState(0);
  const [b, setB] = useState(3.141592653589793);
  const [y, setY] = useState(1);
  const [order, setOrder] = useState(6);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState("");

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
                          checks: [series.radiusNote]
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

      {entries.length === 0 ? (
        <Card>
          <p className="small muted" style={{ margin: 0 }}>
            Choose an operation to compute a result. Each answer keeps its method and verification
            notes so the reasoning stays visible.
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
              <div className="matrix-out" style={{ marginTop: 10 }}>
                {entry.series.coefficients
                  .map((c, n) => `c${n} = ${Number(c.toPrecision(10))}`)
                  .join("   ")}
              </div>
            ) : null}
          </Card>
        ))
      )}
    </div>
  );
}
