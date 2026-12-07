// Complex numbers: rectangular, polar and nth roots.

import { useMemo, useState } from "react";
import {
  Cx,
  abs,
  add,
  arg,
  conj,
  cx,
  div,
  mul,
  pow,
  sub
} from "../lib/complex";
import type { AngleMode } from "../lib/expr";
import type { DisplayOptions } from "../lib/format";
import { formatNumber } from "../lib/format";
import { Card, Field, Note, Table } from "./ui";

export function ComplexPanel({
  angleMode,
  display
}: {
  angleMode: AngleMode;
  display: DisplayOptions;
}) {
  const [a1, setA1] = useState(3);
  const [b1, setB1] = useState(4);
  const [a2, setA2] = useState(1);
  const [b2, setB2] = useState(-2);
  const [rootN, setRootN] = useState(3);

  const z1: Cx = useMemo(() => cx(a1, b1), [a1, b1]);
  const z2: Cx = useMemo(() => cx(a2, b2), [a2, b2]);

  const fmt = (value: number) => formatNumber(value, display);
  const argUnit = angleMode === "deg" ? "°" : " rad";
  const angle = (z: Cx) => {
    const theta = arg(z);
    return angleMode === "deg" ? (theta * 180) / Math.PI : theta;
  };
  const polar = (z: Cx) => `${fmt(abs(z))} ∠ ${fmt(angle(z))}${argUnit}`;
  const rectangular = (z: Cx) => {
    const im = Math.abs(z.im) < 1e-12 ? 0 : z.im;
    const re = Math.abs(z.re) < 1e-12 ? 0 : z.re;
    if (im === 0) return fmt(re);
    const imText = `${Math.abs(im) === 1 ? "" : fmt(Math.abs(im))}i`;
    if (re === 0) return `${im < 0 ? "−" : ""}${imText}`;
    return `${fmt(re)} ${im < 0 ? "−" : "+"} ${imText}`;
  };

  const quotient = z2.re === 0 && z2.im === 0 ? null : div(z1, z2);

  return (
    <div className="panel">
      <div className="columns">
        <Card title="z₁" hint={polar(z1)}>
          <div className="grid-fields">
            <Field label="real a">
              <input className="input" value={a1} onChange={(e) => setA1(Number(e.target.value))} />
            </Field>
            <Field label="imaginary b">
              <input className="input" value={b1} onChange={(e) => setB1(Number(e.target.value))} />
            </Field>
          </div>
          <div className="result-hero" style={{ fontSize: 22, marginTop: 12 }}>
            {rectangular(z1)}
          </div>
        </Card>

        <Card title="z₂" hint={polar(z2)}>
          <div className="grid-fields">
            <Field label="real c">
              <input className="input" value={a2} onChange={(e) => setA2(Number(e.target.value))} />
            </Field>
            <Field label="imaginary d">
              <input className="input" value={b2} onChange={(e) => setB2(Number(e.target.value))} />
            </Field>
          </div>
          <div className="result-hero" style={{ fontSize: 22, marginTop: 12 }}>
            {rectangular(z2)}
          </div>
        </Card>
      </div>

      <Card title="Arithmetic" hint="rectangular and polar forms">
        <Table
          head={["Operation", "Rectangular", "Polar"]}
          rows={[
            ["z₁ + z₂", rectangular(add(z1, z2)), polar(add(z1, z2))],
            ["z₁ − z₂", rectangular(sub(z1, z2)), polar(sub(z1, z2))],
            ["z₁ × z₂", rectangular(mul(z1, z2)), polar(mul(z1, z2))],
            [
              "z₁ ÷ z₂",
              quotient ? rectangular(quotient) : "undefined",
              quotient ? polar(quotient) : "division by zero"
            ],
            ["z₁ ^ z₂", rectangular(pow(z1, z2)), polar(pow(z1, z2))]
          ]}
        />
        {quotient === null ? (
          <div style={{ marginTop: 10 }}>
            <Note tone="warn">
              Division by zero is undefined in ℂ — the modulus of z₂ is 0, so no multiplicative inverse
              exists.
            </Note>
          </div>
        ) : null}
      </Card>

      <div className="columns">
        <Card title="Properties of z₁">
          <Table
            head={["Quantity", "Value"]}
            rows={[
              ["modulus |z₁|", fmt(abs(z1))],
              ["argument arg z₁", `${fmt(angle(z1))}${argUnit}`],
              ["conjugate", rectangular(conj(z1))],
              ["real part", fmt(z1.re)],
              ["imaginary part", fmt(z1.im)]
            ]}
          />
          <Note tone="ok">
            |z₁|² = a² + b² = {fmt(abs(z1) ** 2)}, and z₁ · z̄₁ = {fmt(mul(z1, conj(z1)).re)} — both real,
            as they must be.
          </Note>
        </Card>

        <Card title="nth roots of z₁" hint="principal argument branch">
          <div className="grid-fields">
            <Field label="n">
              <input
                className="input"
                value={rootN}
                onChange={(e) => setRootN(Math.max(1, Math.min(12, Math.round(Number(e.target.value)))))}
              />
            </Field>
          </div>
          <div className="stack" style={{ marginTop: 10 }}>
            {Array.from({ length: rootN }, (_, k) => {
              const r = Math.pow(abs(z1), 1 / rootN);
              const theta = arg(z1) / rootN + (2 * Math.PI * k) / rootN;
              const root = cx(r * Math.cos(theta), r * Math.sin(theta));
              const deg = angleMode === "deg" ? `${fmt((theta * 180) / Math.PI)}°` : `${fmt(theta)} rad`;
              return (
                <span className="chip" key={k}>
                  w{k + 1} = {rectangular(root)} · {deg}
                </span>
              );
            })}
          </div>
          <p className="small muted" style={{ marginBottom: 0 }}>
            Roots are equally spaced around a circle of radius |z₁|^(1/n), separated by 2π/n.
          </p>
        </Card>
      </div>
    </div>
  );
}
