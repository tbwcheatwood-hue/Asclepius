// Boolean algebra and set theory.

import { useMemo, useState } from "react";
import { parseSet, renderSet, setOperations, truthTable } from "../lib/logic";
import { Card, Field, Note, Table } from "./ui";

export function LogicPanel() {
  const [expression, setExpression] = useState("A and (B or not C)");
  const [setA, setSetA] = useState("1, 2, 3, 4");
  const [setB, setSetB] = useState("3, 4, 5");

  const table = useMemo(() => {
    try {
      return { data: truthTable(expression), error: "" };
    } catch (error) {
      return { data: null, error: error instanceof Error ? error.message : "Invalid expression" };
    }
  }, [expression]);

  const ops = useMemo(() => setOperations(parseSet(setA), parseSet(setB)), [setA, setB]);

  return (
    <div className="panel">
      <div className="columns wide-left">
        <Card title="Truth table" hint="variables A–F, up to 64 rows">
          <label className="field">
            <span className="field-label">Boolean expression</span>
            <input
              className="input"
              value={expression}
              onChange={(e) => setExpression(e.target.value)}
              spellCheck={false}
            />
          </label>
          <p className="small muted" style={{ marginTop: 8, marginBottom: 0 }}>
            Operators: <span className="mono">not ¬ !</span> · <span className="mono">and &amp;&amp; ∧</span> ·{" "}
            <span className="mono">or || ∨</span> · <span className="mono">xor ⊕</span> ·{" "}
            <span className="mono">-&gt; implies</span> · <span className="mono">&lt;-&gt; iff</span>. Use{" "}
            <span className="mono">true</span>/<span className="mono">false</span> for constants.
          </p>

          {table.error ? (
            <div style={{ marginTop: 12 }}>
              <Note tone="danger">{table.error}</Note>
            </div>
          ) : null}

          {table.data ? (
            <>
              <div className="row" style={{ marginTop: 12 }}>
                <span className="badge">{table.data.classification}</span>
                <span className="chip">
                  {table.data.trueCount} / {table.data.rows.length} rows true
                </span>
              </div>
              <div className="scroll-y" style={{ maxHeight: 340, marginTop: 10 }}>
                <table className="truth">
                  <thead>
                    <tr>
                      {table.data.variables.map((v) => (
                        <th key={v}>{v}</th>
                      ))}
                      <th>result</th>
                    </tr>
                  </thead>
                  <tbody>
                    {table.data.rows.map((row, index) => (
                      <tr key={index}>
                        {row.values.map((value, i) => (
                          <td key={i} className={value ? "is-true" : "is-false"}>
                            {value ? "T" : "F"}
                          </td>
                        ))}
                        <td className={row.result ? "is-true" : "is-false"}>
                          {row.result ? "T" : "F"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : null}
        </Card>

        <Card title="Set theory" hint="commas or spaces">
          <div className="grid-fields">
            <Field label="Set A">
              <input className="input" value={setA} onChange={(e) => setSetA(e.target.value)} />
            </Field>
            <Field label="Set B">
              <input className="input" value={setB} onChange={(e) => setSetB(e.target.value)} />
            </Field>
          </div>

          <Table
            head={["Operation", "Result"]}
            rows={[
              ["A", renderSet(ops.a)],
              ["B", renderSet(ops.b)],
              ["A ∪ B", `${renderSet(ops.union)}  (|A ∪ B| = ${ops.union.length})`],
              ["A ∩ B", `${renderSet(ops.intersection)}  (${ops.intersection.length})`],
              ["A − B", `${renderSet(ops.difference)}  (${ops.difference.length})`],
              ["A △ B", `${renderSet(ops.symmetric)}  (${ops.symmetric.length})`],
              ["A ⊆ B", ops.aSubsetB ? "true" : "false"],
              ["B ⊆ A", ops.bSubsetA ? "true" : "false"],
              ["|A × B|", String(ops.productSize)]
            ]}
          />

          <Note>
            Sets are de-duplicated and sorted numerically when every element parses as a number, so{" "}
            <span className="mono">{`{3, 1, 2, 1}`}</span> becomes <span className="mono">{`{ 1, 2, 3 }`}</span>.
          </Note>
        </Card>
      </div>

      <Card title="Related ideas">
        <div className="columns">
          <div className="small muted">
            <p style={{ margin: 0 }}>
              A <strong>tautology</strong> is true under every assignment — for example{" "}
              <span className="mono">A or not A</span>. A <strong>contradiction</strong> is never true, as
              in <span className="mono">A and not A</span>. Everything else is <strong>contingent</strong>.
              De Morgan&apos;s laws let you rewrite <span className="mono">not (A and B)</span> as{" "}
              <span className="mono">not A or not B</span>.
            </p>
          </div>
          <div className="small muted">
            <p style={{ margin: 0 }}>
              The power set of a set with n elements has 2ⁿ members, and the Cartesian product of sets of
              sizes m and n has mn ordered pairs. Both facts follow from the same counting principle used
              by the truth table above.
            </p>
          </div>
        </div>
      </Card>
    </div>
  );
}
