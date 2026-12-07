// Shared workspace manager: variables, custom functions, angle/precision modes
// and named-workspace import/export hooks. Every panel reads this store, so a
// value defined here is immediately available in the calculator and graphs.

import { useEffect, useState } from "react";
import { evaluate } from "../lib/expr";
import { useWorkspace } from "../lib/useWorkspace";
import {
  defineSymbol,
  patchWorkspace,
  removeFunction,
  removeVariable,
  setVariable
} from "../lib/workspace";
import { Card, Field, Note, Segmented, Table } from "./ui";

interface Message {
  tone: "ok" | "danger";
  text: string;
}

function formatValue(value: number): string {
  if (!Number.isFinite(value)) return String(value);
  const magnitude = Math.abs(value);
  if (magnitude !== 0 && (magnitude >= 1e12 || magnitude < 1e-9)) return value.toExponential(10);
  return String(Number(value.toPrecision(12)));
}

export function WorkspacePanel({
  onExport,
  onImport
}: {
  /** Wired by the app shell: writes a .calcmaster.json file. */
  onExport?: () => void;
  /** Wired by the app shell: reads a .calcmaster.json file. */
  onImport?: () => void;
}) {
  const workspace = useWorkspace();
  const [nameDraft, setNameDraft] = useState(workspace.name);
  const [message, setMessage] = useState<Message | null>(null);

  const [variableName, setVariableName] = useState("");
  const [variableExpression, setVariableExpression] = useState("");

  const [functionName, setFunctionName] = useState("");
  const [functionParams, setFunctionParams] = useState("x");
  const [functionBody, setFunctionBody] = useState("");
  const [editingFunction, setEditingFunction] = useState<string | null>(null);

  // Follow renames that happen elsewhere (import, reset).
  useEffect(() => {
    setNameDraft(workspace.name);
  }, [workspace.name]);

  const commitName = () => {
    const trimmed = nameDraft.trim();
    if (!trimmed) {
      setNameDraft(workspace.name);
      return;
    }
    if (trimmed !== workspace.name) {
      patchWorkspace({ name: trimmed });
      setMessage({ tone: "ok", text: `Workspace renamed to “${trimmed}”.` });
    }
  };

  const addVariable = () => {
    const name = variableName.trim();
    const source = variableExpression.trim();
    if (!name) {
      setMessage({ tone: "danger", text: "Enter a variable name." });
      return;
    }
    if (!source) {
      setMessage({ tone: "danger", text: "Enter an expression for the value." });
      return;
    }
    const outcome = evaluate(source);
    if (!outcome.ok) {
      setMessage({ tone: "danger", text: outcome.error ?? "The value is not a valid expression." });
      return;
    }
    if (outcome.value.im !== 0 || !Number.isFinite(outcome.value.re)) {
      setMessage({ tone: "danger", text: "A workspace variable must hold a finite real number." });
      return;
    }
    if (!setVariable(name, outcome.value.re)) {
      setMessage({
        tone: "danger",
        text: `“${name}” cannot be used as a variable name: it is reserved or not an identifier.`
      });
      return;
    }
    setMessage({ tone: "ok", text: `Saved ${name} = ${formatValue(outcome.value.re)}.` });
    setVariableName("");
    setVariableExpression("");
  };

  const saveFunction = () => {
    const source = `${functionName.trim()}(${functionParams.trim()}) = ${functionBody.trim()}`;
    const outcome = defineSymbol(source);
    if (!outcome.ok) {
      setMessage({ tone: "danger", text: outcome.error });
      return;
    }
    setMessage({
      tone: "ok",
      text: `${editingFunction ? "Updated" : "Added"} ${outcome.name}(${functionParams.trim()}) for every panel.`
    });
    clearFunctionForm();
  };

  const clearFunctionForm = () => {
    setFunctionName("");
    setFunctionParams("x");
    setFunctionBody("");
    setEditingFunction(null);
  };

  const editFunction = (name: string) => {
    const fn = workspace.functions.find((candidate) => candidate.name === name);
    if (!fn) {
      setMessage({ tone: "danger", text: `“${name}” is no longer defined.` });
      return;
    }
    setFunctionName(fn.name);
    setFunctionParams(fn.params.join(", "));
    setFunctionBody(fn.body);
    setEditingFunction(fn.name);
    setMessage(null);
  };

  const variables = Object.keys(workspace.variables).sort();
  const hasExport = typeof onExport === "function";
  const hasImport = typeof onImport === "function";

  return (
    <div className="stack">
      <Card
        title="Workspace"
        hint={
          <span className="row" style={{ gap: 6 }}>
            <button
              className="btn btn-sm"
              type="button"
              onClick={onExport}
              disabled={!hasExport}
              title={hasExport ? "Write a .calcmaster.json file" : "Import and export are wired by the app shell."}
            >
              Export…
            </button>
            <button
              className="btn btn-sm"
              type="button"
              onClick={onImport}
              disabled={!hasImport}
              title={hasImport ? "Read a .calcmaster.json file" : "Import and export are wired by the app shell."}
            >
              Import…
            </button>
          </span>
        }
      >
        <div className="grid-fields">
          <Field label="Name" hint="Stored in the workspace file">
            <input
              className="input"
              value={nameDraft}
              onChange={(event) => setNameDraft(event.target.value)}
              onBlur={commitName}
              onKeyDown={(event) => {
                if (event.key === "Enter") commitName();
                if (event.key === "Escape") setNameDraft(workspace.name);
              }}
              spellCheck={false}
            />
          </Field>
          <Field label="Angle mode" hint="Applies to every panel">
            <Segmented
              value={workspace.angleMode}
              options={[
                { value: "deg", label: "DEG" },
                { value: "rad", label: "RAD" },
                { value: "grad", label: "GRAD" }
              ]}
              onChange={(value) => patchWorkspace({ angleMode: value })}
            />
          </Field>
          <Field label="Precision" hint="High precision uses 40 decimal digits">
            <Segmented
              value={workspace.precision}
              options={[
                { value: "f64", label: "binary64" },
                { value: "high", label: "high precision" }
              ]}
              onChange={(value) => patchWorkspace({ precision: value })}
            />
          </Field>
        </div>

        {message ? (
          <div style={{ marginTop: 10 }}>
            <Note tone={message.tone === "ok" ? "ok" : "danger"}>{message.text}</Note>
          </div>
        ) : null}

        <Note tone="info">
          High precision routes calculator, notebook and calculus arithmetic through decimal.js at 40
          significant digits, so <span className="mono">0.1 + 0.2</span> is exactly{" "}
          <span className="mono">0.3</span>. Graph sampling stays binary64 for speed; expressions it
          cannot handle fall back to binary64 with a warning rather than guessing.
        </Note>
      </Card>

      <Card title="Variables" hint={`${variables.length} defined`}>
        <div className="grid-fields">
          <Field label="Name">
            <input
              className="input"
              value={variableName}
              onChange={(event) => setVariableName(event.target.value)}
              placeholder="k"
              spellCheck={false}
            />
          </Field>
          <Field label="Value expression">
            <input
              className="input"
              value={variableExpression}
              onChange={(event) => setVariableExpression(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") addVariable();
              }}
              placeholder="1.380649e-23"
              spellCheck={false}
            />
          </Field>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn btn-sm btn-primary" type="button" onClick={addVariable}>
            Add / update variable
          </button>
        </div>

        {variables.length === 0 ? (
          <p className="small muted" style={{ marginTop: 12, marginBottom: 0 }}>
            No shared variables yet. A variable defined here resolves in the calculator, graphs,
            calculus, matrices and the notebook.
          </p>
        ) : (
          <div style={{ marginTop: 12 }}>
            <Table
              head={["Name", "Value", ""]}
              rows={variables.map((name) => [
                name,
                formatValue(workspace.variables[name]),
                <button
                  key={`del-${name}`}
                  className="btn btn-sm btn-ghost"
                  type="button"
                  onClick={() => {
                    removeVariable(name);
                    setMessage({ tone: "ok", text: `Removed ${name}.` });
                  }}
                  title={`Remove ${name}`}
                >
                  remove
                </button>
              ])}
            />
          </div>
        )}
      </Card>

      <Card title="Custom functions" hint={`${workspace.functions.length} defined`}>
        <div className="grid-fields">
          <Field label="Name">
            <input
              className="input"
              value={functionName}
              onChange={(event) => setFunctionName(event.target.value)}
              placeholder="f"
              spellCheck={false}
            />
          </Field>
          <Field label="Parameters" hint="1–4, comma separated">
            <input
              className="input"
              value={functionParams}
              onChange={(event) => setFunctionParams(event.target.value)}
              placeholder="x, y"
              spellCheck={false}
            />
          </Field>
          <Field label="Body" hint="Any calculator expression">
            <input
              className="input"
              value={functionBody}
              onChange={(event) => setFunctionBody(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") saveFunction();
              }}
              placeholder="x^3 - 2*x"
              spellCheck={false}
            />
          </Field>
        </div>
        <div className="row" style={{ marginTop: 10, gap: 8 }}>
          <button className="btn btn-sm btn-primary" type="button" onClick={saveFunction}>
            {editingFunction ? `Update ${editingFunction}` : "Add function"}
          </button>
          {editingFunction ? (
            <button className="btn btn-sm btn-ghost" type="button" onClick={clearFunctionForm}>
              Cancel edit
            </button>
          ) : null}
        </div>

        {workspace.functions.length === 0 ? (
          <p className="small muted" style={{ marginTop: 12, marginBottom: 0 }}>
            No custom functions yet. <span className="mono">f(x) = x^3 - 2*x</span> becomes callable
            everywhere, including inside other definitions.
          </p>
        ) : (
          <div style={{ marginTop: 12 }}>
            <Table
              head={["Function", "Parameters", "Body", ""]}
              rows={workspace.functions.map((fn) => [
                fn.name,
                fn.params.join(", "),
                <span className="mono small" key={`body-${fn.name}`}>
                  {fn.body}
                </span>,
                <span className="row" style={{ gap: 6 }} key={`actions-${fn.name}`}>
                  <button
                    className="btn btn-sm btn-ghost"
                    type="button"
                    onClick={() => editFunction(fn.name)}
                    title={`Edit ${fn.name}`}
                  >
                    edit
                  </button>
                  <button
                    className="btn btn-sm btn-ghost"
                    type="button"
                    onClick={() => {
                      removeFunction(fn.name);
                      setMessage({ tone: "ok", text: `Removed ${fn.name}(…).` });
                    }}
                    title={`Remove ${fn.name}`}
                  >
                    remove
                  </button>
                </span>
              ])}
            />
          </div>
        )}
      </Card>
    </div>
  );
}
