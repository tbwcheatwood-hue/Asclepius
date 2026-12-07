// The calculator: expression entry, keypad, step trace, result forms, history.

import { useEffect, useMemo, useRef, useState } from "react";
import type { Cx } from "../lib/complex";
import { AngleMode, EvalResult, evaluate } from "../lib/expr";
import { DisplayOptions, describeValue, formatNumber } from "../lib/format";
import type { HistoryEntry } from "../lib/history";
import { Card, Note, Stat, Table } from "./ui";

interface Key {
  label: string;
  insert?: string;
  action?: "clear" | "back" | "equals" | "negate";
  tone?: "fn" | "op" | "danger";
  wide?: boolean;
}

const SCI_KEYS: Key[] = [
  { label: "sin", insert: "sin(", tone: "fn" },
  { label: "cos", insert: "cos(", tone: "fn" },
  { label: "tan", insert: "tan(", tone: "fn" },
  { label: "ln", insert: "ln(", tone: "fn" },
  { label: "log", insert: "log(", tone: "fn" },
  { label: "√", insert: "sqrt(", tone: "fn" },
  { label: "x²", insert: "^2", tone: "fn" },
  { label: "xʸ", insert: "^", tone: "fn" },
  { label: "n!", insert: "!", tone: "fn" },
  { label: "π", insert: "pi", tone: "fn" },
  { label: "(", insert: "(", tone: "op" },
  { label: ")", insert: ")", tone: "op" },
  { label: "%", insert: "%", tone: "op" },
  { label: "ans", insert: "ans", tone: "op" },
  { label: "e", insert: "e", tone: "fn" }
];

const PAD_KEYS: Key[] = [
  { label: "7", insert: "7" },
  { label: "8", insert: "8" },
  { label: "9", insert: "9" },
  { label: "÷", insert: "/", tone: "op" },
  { label: "⌫", action: "back", tone: "danger" },
  { label: "4", insert: "4" },
  { label: "5", insert: "5" },
  { label: "6", insert: "6" },
  { label: "×", insert: "*", tone: "op" },
  { label: "C", action: "clear", tone: "danger" },
  { label: "1", insert: "1" },
  { label: "2", insert: "2" },
  { label: "3", insert: "3" },
  { label: "−", insert: "-", tone: "op" },
  { label: "(", insert: "(", tone: "op" },
  { label: "0", insert: "0" },
  { label: ".", insert: "." },
  { label: "±", action: "negate" },
  { label: "+", insert: "+", tone: "op" },
  { label: ")", insert: ")", tone: "op" }
];

export function Calculator({
  angleMode,
  display,
  ans,
  history,
  onCommit,
  onSelectHistory,
  onClearHistory
}: {
  angleMode: AngleMode;
  display: DisplayOptions;
  ans: number;
  history: HistoryEntry[];
  onCommit: (expression: string, value: Cx) => void;
  onSelectHistory: (expression: string) => void;
  onClearHistory: () => void;
}) {
  const [expression, setExpression] = useState("2*pi*5^2");
  const [copied, setCopied] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  // Reuse an expression chosen from the history panel.
  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<string>).detail;
      if (typeof detail === "string") setExpression(detail);
    };
    window.addEventListener("calcmaster:reuse", handler);
    return () => window.removeEventListener("calcmaster:reuse", handler);
  }, []);

  const result: EvalResult = useMemo(
    () => evaluate(expression, { angleMode, vars: { ans } }),
    [expression, angleMode, ans]
  );
  const forms = describeValue(result.value, display);

  const insert = (text: string) => {
    const el = inputRef.current;
    const start = el?.selectionStart ?? expression.length;
    const end = el?.selectionEnd ?? expression.length;
    const next = expression.slice(0, start) + text + expression.slice(end);
    setExpression(next);
    requestAnimationFrame(() => {
      el?.focus();
      const caret = start + text.length;
      el?.setSelectionRange(caret, caret);
    });
  };

  const backspace = () => {
    const el = inputRef.current;
    const start = el?.selectionStart ?? expression.length;
    const end = el?.selectionEnd ?? expression.length;
    if (start !== end) {
      setExpression(expression.slice(0, start) + expression.slice(end));
      return;
    }
    if (start === 0) return;
    setExpression(expression.slice(0, start - 1) + expression.slice(start));
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(start - 1, start - 1);
    });
  };

  const negate = () => {
    setExpression((current) => (current.startsWith("-(") && current.endsWith(")") ? current.slice(2, -1) : `-(${current})`));
  };

  const handleKey = (key: Key) => {
    if (key.action === "clear") {
      setExpression("");
      inputRef.current?.focus();
      return;
    }
    if (key.action === "back") {
      backspace();
      return;
    }
    if (key.action === "negate") {
      negate();
      inputRef.current?.focus();
      return;
    }
    if (key.action === "equals") {
      commit();
      return;
    }
    if (key.insert) insert(key.insert);
  };

  const commit = () => {
    if (!result.ok || expression.trim().length === 0) return;
    onCommit(expression, result.value);
    setCopied(false);
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(forms.primary);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  const parseBack = Number(forms.primary.replace("−", "-"));
  const roundTrip = Number.isFinite(parseBack) ? Math.abs(parseBack - result.value.re) : NaN;

  return (
    <div className="calc">
      <div className="stack">
        <Card
          title="Expression"
          hint={
            <span className="small muted">
              <span className="kbd">Enter</span> evaluate · <span className="kbd">Esc</span> clear
            </span>
          }
        >
          <input
            ref={inputRef}
            className="expr-input"
            value={expression}
            onChange={(e) => setExpression(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") commit();
              if (e.key === "Escape") {
                setExpression("");
                e.preventDefault();
              }
            }}
            placeholder="sin(pi/6) + 3!"
            spellCheck={false}
            autoFocus
          />
          <div className="preview">
            <span className="preview-label">preview</span>
            <span className={`preview-value ${result.ok ? "" : "is-error"}`}>
              {expression.trim().length === 0
                ? "—"
                : result.ok
                  ? forms.primary
                  : (result.error ?? "undefined")}
            </span>
          </div>

          <div className="keypad">
            {SCI_KEYS.map((key) => (
              <button
                key={`sci-${key.label}`}
                className={`key ${key.tone === "fn" ? "key-fn" : "key-op"}`}
                onClick={() => handleKey(key)}
                type="button"
              >
                {key.label}
              </button>
            ))}
            {PAD_KEYS.map((key) => (
              <button
                key={`pad-${key.label}`}
                className={`key ${key.tone === "op" ? "key-op" : key.tone === "danger" ? "key-danger" : ""}`}
                onClick={() => handleKey(key)}
                type="button"
              >
                {key.label}
              </button>
            ))}
            <button className="key key-eq" onClick={commit} type="button">
              = evaluate
            </button>
          </div>
        </Card>

        <Card
          title="Result"
          hint={
            <span className="row">
              {copied ? <span className="small muted">copied</span> : null}
              <button className="btn btn-sm btn-ghost" onClick={copy} type="button">
                Copy
              </button>
            </span>
          }
        >
          {result.ok ? (
            <>
              <div className="result-hero">{forms.primary}</div>
              <div className="result-forms">
                <Stat label="Decimal" value={forms.decimal} />
                <Stat label="Scientific" value={forms.scientific} />
                {forms.fraction ? <Stat label="Fraction" value={forms.fraction} /> : null}
                {forms.exact ? <Stat label="Exact form" value={forms.exact} /> : null}
                {forms.polar ? <Stat label="Polar" value={forms.polar} /> : null}
                <Stat
                  label="Angle mode"
                  value={angleMode === "deg" ? "degrees" : "radians"}
                  note={`${display.decimals} decimal places`}
                />
              </div>
            </>
          ) : (
            <Note tone="danger">
              {result.error ?? "Undefined expression."}
              {result.errorAt !== undefined ? (
                <span className="mono small"> (position {result.errorAt + 1})</span>
              ) : null}
            </Note>
          )}

          {result.warnings.length > 0 ? (
            <div className="stack" style={{ marginTop: 12 }}>
              {result.warnings.map((warning) => (
                <Note key={warning} tone="warn">
                  {warning}
                </Note>
              ))}
            </div>
          ) : null}
        </Card>

        <Card title="Step trace" hint="every sub-expression, in evaluation order">
          {result.steps.length === 0 ? (
            <p className="small muted" style={{ margin: 0 }}>
              Enter an expression to see each intermediate value.
            </p>
          ) : (
            <div className="steps">
              {result.steps.map((step, index) => (
                <div className="step-row" key={`${step.text}-${index}`}>
                  <span className="step-expr">{step.text}</span>
                  <span className="step-val">{step.value}</span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      <div className="stack">
        <Card title="Input analysis">
          <div className="pill-row">
            <span className="chip">mode: {angleMode}</span>
            <span className="chip">precision: {display.decimals} dp</span>
            <span className="chip">ans: {formatNumber(ans, display)}</span>
            {result.functions.map((fn) => (
              <span className="chip" key={fn}>
                fn {fn}
              </span>
            ))}
            {result.variables.map((v) => (
              <span className="chip" key={v}>
                var {v}
              </span>
            ))}
            {result.ok ? <span className="badge">defined</span> : <span className="badge">undefined</span>}
          </div>
          <p className="small muted" style={{ marginBottom: 0 }}>
            Assumptions: trigonometric arguments are read in{" "}
            {angleMode === "deg" ? "degrees" : "radians"}; <span className="mono">ans</span> holds the
            previous real result; implicit multiplication is allowed (<span className="mono">2π</span>,{" "}
            <span className="mono">3(4+1)</span>).
          </p>
        </Card>

        <Card title="Verification">
          <Table
            head={["Check", "Value"]}
            rows={[
              ["Display round-trip", Number.isFinite(roundTrip) ? formatNumber(roundTrip, { ...display, decimals: 12 }) : "n/a"],
              ["Significant digits available", "15–16 (binary64)"],
              ["Imaginary part", formatNumber(result.value.im, display)],
              ["Exact recognition", forms.exact ?? "no closed form matched"]
            ]}
          />
          <Note tone="info">
            Results are computed in IEEE-754 double precision. A value of about 10⁻¹⁶ is rounding noise,
            and cancelled digits reduce accuracy — keep that in mind before critical engineering use.
          </Note>
        </Card>

        <Card
          title="History"
          hint={
            <button className="btn btn-sm btn-ghost" onClick={onClearHistory} type="button">
              clear
            </button>
          }
        >
          {history.length === 0 ? (
            <p className="small muted" style={{ margin: 0 }}>
              Evaluated expressions appear here. Click one to reuse it.
            </p>
          ) : (
            <div className="history">
              {history.map((entry) => (
                <button
                  key={entry.id}
                  className="history-item"
                  onClick={() => onSelectHistory(entry.expression)}
                  type="button"
                >
                  <div className="history-expr">{entry.expression}</div>
                  <div className="history-val">= {entry.display}</div>
                </button>
              ))}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
