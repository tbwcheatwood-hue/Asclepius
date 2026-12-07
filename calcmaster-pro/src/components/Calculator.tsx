// The calculator: expression entry, keypad, step trace, result forms, history.

import { useEffect, useMemo, useRef, useState } from "react";
import type { Cx } from "../lib/complex";
import { AngleMode, EvalResult, evaluate } from "../lib/expr";
import { DisplayOptions, describeValue, formatNumber } from "../lib/format";
import type { HistoryEntry } from "../lib/history";
import { Card, Note, Stat, Table } from "./ui";
import { MathDisplay } from "./MathDisplay";
import { defineSymbol, setVariable } from "../lib/workspace";
import { useWorkspace } from "../lib/useWorkspace";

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

interface Definition {
  kind: "variable" | "function";
  name: string;
  /** The expression to evaluate for a preview (the function body, or the value). */
  body: string;
  /** The whole line, as accepted by the workspace validator. */
  source: string;
}

const FUNCTION_DEF = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*=\s*([\s\S]+)$/;
const VARIABLE_DEF = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([\s\S]+)$/;

/** Recognises `k = 5` and `f(x) = x^3 - 2*x` without touching ordinary maths. */
function detectDefinition(source: string): Definition | null {
  const fn = FUNCTION_DEF.exec(source);
  if (fn) {
    return { kind: "function", name: fn[1], body: fn[3].trim(), source: source.trim() };
  }
  const variable = VARIABLE_DEF.exec(source);
  if (variable) {
    return { kind: "variable", name: variable[1], body: variable[2].trim(), source: source.trim() };
  }
  return null;
}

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
  const [saveMessage, setSaveMessage] = useState<{ tone: "ok" | "danger"; text: string } | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const workspace = useWorkspace();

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

  const definition = useMemo(() => detectDefinition(expression), [expression]);
  const definitionValue = useMemo(
    () => (definition ? evaluate(definition.body, { angleMode, vars: { ans } }) : null),
    [definition, angleMode, ans]
  );

  useEffect(() => {
    setSaveMessage(null);
  }, [expression]);

  const saveDefinition = () => {
    if (!definition) return;
    if (definition.kind === "function") {
      const outcome = defineSymbol(definition.source);
      setSaveMessage(
        outcome.ok
          ? { tone: "ok", text: `Saved ${outcome.name}(…) to the workspace.` }
          : { tone: "danger", text: outcome.error }
      );
      return;
    }
    if (!definitionValue || !definitionValue.ok) {
      setSaveMessage({ tone: "danger", text: definitionValue?.error ?? "The right-hand side is not valid." });
      return;
    }
    if (definitionValue.value.im !== 0 || !Number.isFinite(definitionValue.value.re)) {
      setSaveMessage({ tone: "danger", text: "A workspace variable must hold a finite real number." });
      return;
    }
    if (!setVariable(definition.name, definitionValue.value.re)) {
      setSaveMessage({
        tone: "danger",
        text: `“${definition.name}” cannot be used as a variable name (reserved or already a function).`
      });
      return;
    }
    setSaveMessage({
      tone: "ok",
      text: `Saved ${definition.name} = ${formatNumber(definitionValue.value.re, display)} to the workspace.`
    });
  };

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
            <span
              className={`preview-value ${
                definition ? (definitionValue?.ok ? "" : "is-error") : result.ok ? "" : "is-error"
              }`}
            >
              {expression.trim().length === 0
                ? "—"
                : definition
                  ? definitionValue?.ok
                    ? formatNumber(definitionValue.value.re, display)
                    : (definitionValue?.error ?? "undefined")
                  : result.ok
                    ? forms.primary
                    : (result.error ?? "undefined")}
            </span>
          </div>

          <div style={{ marginTop: 10 }}>
            <MathDisplay source={expression} label="Typeset input" />
          </div>

          {definition ? (
            <div className="row" style={{ marginTop: 10, gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <button className="btn btn-sm btn-primary" type="button" onClick={saveDefinition}>
                Save to workspace
              </button>
              <span className="small muted">
                {definition.kind === "function"
                  ? `defines ${definition.name}(…) for every panel`
                  : `defines ${definition.name} for every panel`}
              </span>
              {saveMessage ? (
                <span
                  className="small"
                  style={{ color: saveMessage.tone === "ok" ? "var(--ok)" : "var(--danger)" }}
                >
                  {saveMessage.text}
                </span>
              ) : null}
            </div>
          ) : null}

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
              <div style={{ marginTop: 10 }}>
                <MathDisplay
                  source={definition ? definition.source : `${expression} = ${forms.primary}`}
                  label="Typeset result"
                />
              </div>
              <div className="result-forms">
                <Stat label="Decimal" value={forms.decimal} />
                <Stat label="Scientific" value={forms.scientific} />
                {forms.fraction ? <Stat label="Fraction" value={forms.fraction} /> : null}
                {forms.exact ? <Stat label="Exact form" value={forms.exact} /> : null}
                {forms.polar ? <Stat label="Polar" value={forms.polar} /> : null}
                <Stat
                  label="Angle mode"
                  value={angleMode === "deg" ? "degrees" : angleMode === "grad" ? "gradians" : "radians"}
                  note={`${display.decimals} decimal places · ${
                    workspace.precision === "high" ? "high precision" : "binary64"
                  }`}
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
            <span className="chip">precision: {workspace.precision === "high" ? "high" : "f64"}</span>
            <span className="chip">display: {display.decimals} dp</span>
            <span className="chip">ans: {formatNumber(ans, display)}</span>
            {Object.keys(workspace.variables).map((name) => (
              <span className="chip" key={`ws-var-${name}`}>
                ws {name} = {formatNumber(workspace.variables[name], display)}
              </span>
            ))}
            {workspace.functions.map((fn) => (
              <span className="chip" key={`ws-fn-${fn.name}`}>
                ws {fn.name}({fn.params.join(", ")})
              </span>
            ))}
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
            {angleMode === "deg" ? "degrees" : angleMode === "grad" ? "gradians" : "radians"};{" "}
            <span className="mono">ans</span> holds the previous real result; workspace variables and
            functions resolve automatically; implicit multiplication is allowed ({" "}
            <span className="mono">2π</span>, <span className="mono">3(4+1)</span>).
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
