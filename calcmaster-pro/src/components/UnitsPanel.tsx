// Unit conversion with dimensional analysis.

import { useMemo, useState } from "react";
import type { DisplayOptions } from "../lib/format";
import { formatNumber } from "../lib/format";
import { UNIT_CATEGORIES, categoryOf, convert } from "../lib/units";
import { Card, Field, Note, Table } from "./ui";

export function UnitsPanel({ display }: { display: DisplayOptions }) {
  const [categoryId, setCategoryId] = useState("length");
  const category = categoryOf(categoryId) ?? UNIT_CATEGORIES[0];
  const [fromId, setFromId] = useState(category.units[0].id);
  const [toId, setToId] = useState(category.units[1].id);
  const [value, setValue] = useState("1");

  const numeric = Number(value);
  const conversion = useMemo(
    () => (Number.isFinite(numeric) ? convert(category.id, fromId, toId, numeric) : null),
    [category.id, fromId, toId, numeric]
  );

  const switchCategory = (id: string) => {
    const next = categoryOf(id);
    if (!next) return;
    setCategoryId(id);
    setFromId(next.units[0].id);
    setToId(next.units[1].id);
  };

  const fmt = (n: number) => formatNumber(n, display);

  return (
    <div className="panel">
      <div className="columns">
        <Card title="Conversion">
          <div className="grid-fields">
            <Field label="Category">
              <select
                className="select"
                value={categoryId}
                onChange={(e) => switchCategory(e.target.value)}
              >
                {UNIT_CATEGORIES.map((cat) => (
                  <option key={cat.id} value={cat.id}>
                    {cat.name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Value">
              <input className="input" value={value} onChange={(e) => setValue(e.target.value)} />
            </Field>
          </div>

          <div className="grid-fields" style={{ marginTop: 12 }}>
            <Field label="From">
              <select className="select" value={fromId} onChange={(e) => setFromId(e.target.value)}>
                {category.units.map((unit) => (
                  <option key={unit.id} value={unit.id}>
                    {unit.name} ({unit.symbol})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="To">
              <select className="select" value={toId} onChange={(e) => setToId(e.target.value)}>
                {category.units.map((unit) => (
                  <option key={unit.id} value={unit.id}>
                    {unit.name} ({unit.symbol})
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <div className="row" style={{ marginTop: 12 }}>
            <button
              className="btn btn-sm"
              onClick={() => {
                const previous = fromId;
                setFromId(toId);
                setToId(previous);
              }}
            >
              ⇄ swap
            </button>
            <span className="chip">dimension {category.dimension}</span>
          </div>

          {conversion ? (
            <div style={{ marginTop: 18 }}>
              <div className="unit-result">
                <span className="unit-value">{fmt(conversion.value)}</span>
                <span className="unit-symbol">{conversion.to.symbol}</span>
              </div>
              <p className="small muted" style={{ margin: "6px 0 0" }}>
                {conversion.equation} · base unit {category.base}: {fmt(conversion.baseValue)}
              </p>
            </div>
          ) : (
            <div style={{ marginTop: 16 }}>
              <Note tone="warn">Enter a numeric value to convert.</Note>
            </div>
          )}
        </Card>

        <Card title="Dimensional analysis">
          <Table
            head={["Quantity", "Value"]}
            rows={[
              ["Category", category.name],
              ["Dimension", `${category.dimension} (base: ${category.base})`],
              ["From factor", `${fmt(conversion?.from.factor ?? category.units[0].factor)} per base unit`],
              ["To factor", `${fmt(conversion?.to.factor ?? category.units[1].factor)} per base unit`],
              [
                "Offset applied",
                conversion?.from.offset || conversion?.to.offset
                  ? "yes (affine scale, e.g. temperature)"
                  : "none (pure ratio)"
              ]
            ]}
          />
          <Note>
            Conversions go through the base unit: <span className="mono">value × factor + offset</span>{" "}
            then <span className="mono">(base − offset) ÷ factor</span>. Temperature is affine, so a
            ratio-only conversion would be wrong.
          </Note>
        </Card>
      </div>

      <Card title="All units in this category" hint={`from ${fmt(numeric || 0)} ${conversion?.from.symbol ?? ""}`}>
        <Table
          head={["Unit", "Symbol", "Value"]}
          rows={category.units.map((unit) => {
            const result = Number.isFinite(numeric)
              ? convert(category.id, fromId, unit.id, numeric)
              : null;
            return [unit.name, unit.symbol, result ? fmt(result.value) : "—"];
          })}
        />
      </Card>
    </div>
  );
}
