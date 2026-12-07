// Programmer view: synchronized integer bases, a clickable bit grid, BigInt
// bitwise operations and an IEEE-754 bit inspector.

import { useMemo, useState } from "react";
import {
  applyBinary,
  bitAt,
  decodeFloat32,
  decodeFloat64,
  encodeFloat64,
  formatInteger,
  maskFor,
  normalize,
  notBits,
  parseInteger,
  toBitString,
  toggleBit
} from "../lib/bits";
import type { BitWidth, NumberBase, Signedness } from "../lib/bits";
import { Card, Field, Note, Segmented, Table } from "./ui";

type IntBase = "hex" | "dec" | "oct" | "bin";

const BASE_OF: Record<IntBase, NumberBase> = { hex: 16, dec: 10, oct: 8, bin: 2 };
const LABEL_OF: Record<IntBase, string> = { hex: "HEX", dec: "DEC", oct: "OCT", bin: "BIN" };

export function ProgrammerPanel() {
  const [width, setWidth] = useState<BitWidth>(32);
  const [signedness, setSignedness] = useState<Signedness>("unsigned");
  const [bits, setBits] = useState<bigint>(0xffn);
  const [editing, setEditing] = useState<{ base: IntBase; text: string } | null>(null);
  const [inputError, setInputError] = useState("");

  const [operandB, setOperandB] = useState("0F");
  const [shiftText, setShiftText] = useState("1");
  const [operation, setOperation] = useState<{ label: string; value: bigint } | string | null>(null);

  const [floatWidth, setFloatWidth] = useState<32 | 64>(64);
  const [floatBits, setFloatBits] = useState<bigint>(encodeFloat64(1));

  const display = (base: IntBase): string => {
    if (editing && editing.base === base) return editing.text;
    const baseNumber = BASE_OF[base];
    const value = formatInteger(bits, baseNumber, width, signedness);
    return baseNumber === 2 ? toBitString(bits, width) : value;
  };

  const changeWidth = (next: BitWidth) => {
    setWidth(next);
    setBits((current) => normalize(current, next));
    setEditing(null);
    setInputError("");
  };

  const onEdit = (base: IntBase, text: string) => {
    setEditing({ base, text });
    const parsed = parseInteger(text, BASE_OF[base], width);
    if (parsed.ok) {
      setBits(parsed.value);
      setInputError("");
      // Once the value is understood every field resynchronises.
      setEditing(null);
    } else {
      setInputError(parsed.error);
    }
  };

  const operandValue = useMemo(() => parseInteger(operandB, 16, width), [operandB, width]);

  const runBinary = (op: "and" | "or" | "xor" | "shl" | "shr" | "rol" | "ror") => {
    const shiftLike = op === "shl" || op === "shr" || op === "rol" || op === "ror";
    const operand = shiftLike ? parseInteger(shiftText, 10, 64) : operandValue;
    if (!operand.ok) {
      setOperation(operand.error);
      return;
    }
    if (!shiftLike && signedness === "signed") {
      // Operand B is entered unsigned; the mask already handles two's complement.
      setOperation(`${op.toUpperCase()} uses B = ${formatInteger(operand.value, 16, width)} (hex)`);
    }
    const result = applyBinary(op, bits, operand.value, width);
    if (!result.ok) {
      setOperation(result.error);
      return;
    }
    setBits(result.value);
    setOperation({ label: op.toUpperCase(), value: result.value });
  };

  const runNot = () => {
    const next = notBits(bits, width);
    setBits(next);
    setOperation({ label: "NOT", value: next });
  };

  const floatFields = floatWidth === 64 ? decodeFloat64(floatBits) : decodeFloat32(floatBits);
  const floatExponentBits = floatWidth === 64 ? 11 : 8;
  const floatMantissaBits = floatWidth === 64 ? 52 : 23;
  const totalFloatBits = floatWidth;

  const toggleFloat = (index: number) => {
    setFloatBits((current) => (current ^ (1n << BigInt(index))) & maskFor(totalFloatBits as BitWidth));
  };

  const loadFloatFromA = () => {
    const masked = bits & maskFor(totalFloatBits as BitWidth);
    setFloatBits(masked);
  };

  const floatBitsList = (from: number, count: number): number[] =>
    Array.from({ length: count }, (_, i) => from - i);

  const floatValueText = floatFields.isNaN
    ? "NaN"
    : floatFields.isInfinite
      ? `${floatFields.sign ? "-" : ""}∞`
      : String(floatFields.value);

  return (
    <div className="panel">
      <div className="columns wide-left">
        <Card title="Integer" hint={`${width}-bit · ${signedness}`}>
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <div>
              <span className="small muted">Width </span>
              <Segmented
                value={String(width)}
                options={[
                  { value: "8", label: "8" },
                  { value: "16", label: "16" },
                  { value: "32", label: "32" },
                  { value: "64", label: "64" }
                ]}
                onChange={(value) => changeWidth(Number(value) as BitWidth)}
              />
            </div>
            <div>
              <span className="small muted">Sign </span>
              <Segmented
                value={signedness}
                options={[
                  { value: "unsigned", label: "unsigned" },
                  { value: "signed", label: "signed" }
                ]}
                onChange={setSignedness}
              />
            </div>
          </div>

          <div className="stack" style={{ marginTop: 12 }}>
            {(["hex", "dec", "oct", "bin"] as IntBase[]).map((base) => (
              <Field key={base} label={LABEL_OF[base]}>
                <input
                  className="input mono"
                  value={display(base)}
                  onChange={(event) => onEdit(base, event.target.value)}
                  spellCheck={false}
                  aria-label={`${LABEL_OF[base]} value`}
                />
              </Field>
            ))}
          </div>

          {inputError ? (
            <div style={{ marginTop: 10 }}>
              <Note tone="danger">{inputError}</Note>
            </div>
          ) : null}

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(8, minmax(0, 1fr))",
              gap: 4,
              marginTop: 12
            }}
          >
            {floatBitsList(width - 1, width).map((index) => {
              const on = bitAt(bits, index, width) === 1;
              return (
                <button
                  key={index}
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setBits(toggleBit(bits, index, width))}
                  title={`bit ${index}`}
                  aria-pressed={on}
                  style={{
                    padding: "4px 0",
                    fontFamily: "var(--mono)",
                    fontSize: 10.5,
                    opacity: on ? 1 : 0.45
                  }}
                >
                  {index}:{on ? 1 : 0}
                </button>
              );
            })}
          </div>
          <p className="small muted" style={{ marginTop: 8, marginBottom: 0 }}>
            Click a bit to flip it. The grid is labelled {width - 1} → 0 (MSB → LSB).
          </p>
        </Card>

        <Card title="Bitwise operations" hint="BigInt, no 32-bit truncation">
          <div className="grid-fields">
            <Field label="A">
              <input
                className="input mono"
                value={formatInteger(bits, 16, width)}
                readOnly
                aria-label="Operand A"
              />
            </Field>
            <Field label="B (hex)">
              <input
                className="input mono"
                value={operandB}
                onChange={(event) => setOperandB(event.target.value)}
                spellCheck={false}
                aria-label="Operand B"
              />
            </Field>
            <Field label="Shift / rotate count">
              <input
                className="input"
                value={shiftText}
                onChange={(event) => setShiftText(event.target.value)}
                aria-label="Shift count"
              />
            </Field>
          </div>

          <div className="pill-row" style={{ marginTop: 10 }}>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("and")}>
              A AND B
            </button>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("or")}>
              A OR B
            </button>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("xor")}>
              A XOR B
            </button>
            <button className="btn btn-sm" type="button" onClick={runNot}>
              NOT A
            </button>
          </div>
          <div className="pill-row" style={{ marginTop: 8 }}>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("shl")}>
              A &lt;&lt; n
            </button>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("shr")}>
              A &gt;&gt; n
            </button>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("rol")}>
              ROL A, n
            </button>
            <button className="btn btn-sm" type="button" onClick={() => runBinary("ror")}>
              ROR A, n
            </button>
          </div>

          {typeof operation === "string" ? (
            <div style={{ marginTop: 10 }}>
              <Note tone="danger">{operation}</Note>
            </div>
          ) : operation ? (
            <div style={{ marginTop: 12 }}>
              <Table
                head={["Base", `${operation.label} result`]}
                rows={[
                  ["HEX", `0x${formatInteger(operation.value, 16, width)}`],
                  ["DEC", formatInteger(operation.value, 10, width, signedness)],
                  ["OCT", formatInteger(operation.value, 8, width)],
                  ["BIN", toBitString(operation.value, width)]
                ]}
              />
              <p className="small muted" style={{ marginBottom: 0 }}>
                The result is now operand A.
              </p>
            </div>
          ) : (
            <Note>Results replace A, so operations can be chained.</Note>
          )}
        </Card>
      </div>

      <Card title="IEEE-754 inspector" hint={`${floatWidth}-bit binary${floatWidth}`}>
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <Segmented
            value={String(floatWidth)}
            options={[
              { value: "32", label: "binary32" },
              { value: "64", label: "binary64" }
            ]}
            onChange={(value) => {
              const next = Number(value) as 32 | 64;
              setFloatWidth(next);
              setFloatBits((current) => current & maskFor(next as BitWidth));
            }}
          />
          <div className="pill-row">
            <button className="btn btn-sm" type="button" onClick={loadFloatFromA}>
              Use A as bits
            </button>
            <button
              className="btn btn-sm"
              type="button"
              onClick={() => setFloatBits(encodeFloat64(1))}
            >
              1.0
            </button>
            <button
              className="btn btn-sm"
              type="button"
              onClick={() => setFloatBits(encodeFloat64(Math.PI))}
            >
              π
            </button>
          </div>
        </div>

        <div style={{ marginTop: 12 }}>
          <span className="small muted">sign</span>
          <div className="row" style={{ gap: 4, marginTop: 4 }}>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => toggleFloat(floatWidth - 1)}
              style={{ fontFamily: "var(--mono)", fontSize: 10.5 }}
              title="sign bit"
            >
              {floatWidth - 1}:{floatFields.sign}
            </button>
          </div>

          <span className="small muted" style={{ display: "block", marginTop: 10 }}>
            exponent ({floatExponentBits} bits)
          </span>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(11, minmax(0, 1fr))",
              gap: 3,
              marginTop: 4
            }}
          >
            {floatBitsList(floatWidth - 2, floatExponentBits).map((index) => {
              const on = Number((floatBits >> BigInt(index)) & 1n) === 1;
              return (
                <button
                  key={index}
                  type="button"
                  className="btn btn-sm"
                  onClick={() => toggleFloat(index)}
                  style={{
                    padding: "3px 0",
                    fontFamily: "var(--mono)",
                    fontSize: 9.5,
                    opacity: on ? 1 : 0.45
                  }}
                  title={`exponent bit ${index}`}
                >
                  {index}:{on ? 1 : 0}
                </button>
              );
            })}
          </div>

          <span className="small muted" style={{ display: "block", marginTop: 10 }}>
            mantissa ({floatMantissaBits} bits)
          </span>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(13, minmax(0, 1fr))",
              gap: 3,
              marginTop: 4
            }}
          >
            {floatBitsList(floatWidth - 2 - floatExponentBits, floatMantissaBits).map((index) => {
              const on = Number((floatBits >> BigInt(index)) & 1n) === 1;
              return (
                <button
                  key={index}
                  type="button"
                  className="btn btn-sm"
                  onClick={() => toggleFloat(index)}
                  style={{
                    padding: "3px 0",
                    fontFamily: "var(--mono)",
                    fontSize: 9.5,
                    opacity: on ? 1 : 0.45
                  }}
                  title={`mantissa bit ${index}`}
                >
                  {index}:{on ? 1 : 0}
                </button>
              );
            })}
          </div>
        </div>

        <div style={{ marginTop: 12 }}>
          <Table
            head={["Field", "Bits", "Value"]}
            rows={[
              ["Sign", String(floatFields.sign), floatFields.sign ? "negative" : "positive"],
              [
                "Exponent",
                floatFields.exponent.toString(2).padStart(floatExponentBits, "0"),
                `${floatFields.exponent} (unbiased ${floatFields.unbiasedExponent})`
              ],
              ["Mantissa", `0x${floatFields.hex}`, floatFields.fraction.toPrecision(12)],
              ["Value", "—", floatValueText],
              [
                "Class",
                "—",
                floatFields.isNaN
                  ? "NaN"
                  : floatFields.isInfinite
                    ? "infinity"
                    : floatFields.isSubnormal
                      ? "subnormal"
                      : "normal"
              ]
            ]}
          />
        </div>
      </Card>
    </div>
  );
}
