// Reactive notebook: a sheet of calculation lines that recompute downstream
// whenever an upstream line changes. Definitions are written to the shared
// workspace, so `k = 5` here is also `k` in the calculator and the graphers.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MathDisplay } from "./MathDisplay";
import { Card, Note } from "./ui";
import {
  evaluateNotebook,
  MAX_NOTEBOOK_CELLS,
  MAX_NOTEBOOK_SOURCE,
  type NotebookCell,
  type NotebookLineResult
} from "../lib/notebook";
import { removeVariable, setVariable, upsertFunction } from "../lib/workspace";
import { useWorkspace } from "../lib/useWorkspace";

const STORAGE_KEY = "calcmaster.notebook.cells.v1";

function newCell(): NotebookCell {
  return { id: `cell-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`, source: "" };
}

function isCell(value: unknown): value is NotebookCell {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as NotebookCell).id === "string" &&
    typeof (value as NotebookCell).source === "string"
  );
}

function loadCells(): NotebookCell[] {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(STORAGE_KEY);
  } catch {
    // Storage disabled: the sheet works in memory for this session.
    return [newCell()];
  }
  if (!raw) return [newCell()];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [newCell()];
    const cells = parsed.filter(isCell).slice(0, MAX_NOTEBOOK_CELLS).map((cell) => ({
      id: cell.id,
      source: cell.source.slice(0, MAX_NOTEBOOK_SOURCE)
    }));
    return cells.length ? cells : [newCell()];
  } catch {
    // Corrupt storage is replaced by a fresh sheet rather than blocking the tab.
    return [newCell()];
  }
}

function LineRow({
  line,
  onChange,
  onEnter,
  onMove,
  onRemove,
  canMoveUp,
  canMoveDown,
  focusRef
}: {
  line: NotebookLineResult;
  onChange: (source: string) => void;
  onEnter: () => void;
  onMove: (direction: -1 | 1) => void;
  onRemove: () => void;
  canMoveUp: boolean;
  canMoveDown: boolean;
  focusRef: (node: HTMLTextAreaElement | null) => void;
}) {
  const isError = line.kind === "error";
  return (
    <div
      className="card"
      style={{
        padding: 10,
        display: "grid",
        gap: 6,
        borderColor: isError ? "var(--danger)" : undefined
      }}
    >
      <div className="row" style={{ alignItems: "flex-start", gap: 8 }}>
        <span className="chip mono" style={{ minWidth: 42, textAlign: "center" }} title={`Line ${line.index}`}>
          #{line.index}
        </span>
        <textarea
          ref={focusRef}
          className="textarea mono"
          value={line.source}
          spellCheck={false}
          rows={line.source.includes("\n") ? 3 : 1}
          placeholder="expression, k = 5, f(x) = x^2 …"
          style={{ flex: 1, resize: "vertical", minHeight: 34 }}
          onChange={(event) => onChange(event.target.value.slice(0, MAX_NOTEBOOK_SOURCE))}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              onEnter();
            }
          }}
          aria-label={`Line ${line.index} source`}
        />
        <span className="row" style={{ gap: 2 }}>
          <button
            className="icon-btn"
            type="button"
            title="Move line up"
            disabled={!canMoveUp}
            onClick={() => onMove(-1)}
          >
            ↑
          </button>
          <button
            className="icon-btn"
            type="button"
            title="Move line down"
            disabled={!canMoveDown}
            onClick={() => onMove(1)}
          >
            ↓
          </button>
          <button className="icon-btn" type="button" title="Delete line" onClick={onRemove}>
            ✕
          </button>
        </span>
      </div>

      {line.kind !== "empty" ? (
        isError ? (
          <span className="small" style={{ color: "var(--danger)" }}>
            {line.error}
          </span>
        ) : (
          <div style={{ display: "grid", gap: 4 }}>
            <div className="row" style={{ alignItems: "baseline", gap: 8, flexWrap: "wrap" }}>
              <span className="mono" style={{ fontSize: 15 }}>
                {line.text}
              </span>
              {line.kind === "definition" ? <span className="chip">workspace</span> : null}
              {line.numeric === null && line.kind === "expression" ? (
                <span className="chip">not a real number</span>
              ) : null}
            </div>
            {line.kind === "expression" ? (
              <MathDisplay source={line.resolved} label={`≈ ${line.text}`} />
            ) : null}
            {line.warnings.map((warning) => (
              <span key={warning} className="small muted">
                {warning}
              </span>
            ))}
          </div>
        )
      ) : null}
    </div>
  );
}

export function NotebookPanel() {
  const workspace = useWorkspace();
  const [cells, setCells] = useState<NotebookCell[]>(loadCells);
  const [notice, setNotice] = useState("");
  const [focusId, setFocusId] = useState<string | null>(null);
  const focusRefs = useRef(new Map<string, HTMLTextAreaElement>());
  const committedVariables = useRef<Set<string>>(new Set());

  const run = useMemo(() => evaluateNotebook(cells, { workspace }), [cells, workspace]);

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(cells));
    } catch {
      // Quota or disabled storage: the sheet still works for this session.
      setNotice("This browser would not save the sheet locally; export a workspace to keep it.");
    }
  }, [cells]);

  // Mirror the sheet's definitions into the shared workspace. Values are only
  // written when they actually changed, so this settles after one pass.
  useEffect(() => {
    for (const [name, value] of Object.entries(run.variables)) {
      if (workspace.variables[name] !== value) setVariable(name, value);
    }
    for (const fn of run.functions) {
      const existing = workspace.functions.find((candidate) => candidate.name === fn.name);
      if (!existing || existing.body !== fn.body || existing.params.join(",") !== fn.params.join(",")) {
        upsertFunction(fn);
      }
    }
    for (const name of [...committedVariables.current]) {
      if (!(name in run.variables)) removeVariable(name);
    }
    committedVariables.current = new Set(Object.keys(run.variables));
  }, [run, workspace]);

  useEffect(() => {
    if (!focusId) return;
    const node = focusRefs.current.get(focusId);
    if (node) {
      node.focus();
      node.setSelectionRange(node.value.length, node.value.length);
    }
    setFocusId(null);
  }, [focusId, cells]);

  const updateCell = useCallback((id: string, source: string) => {
    setCells((current) => current.map((cell) => (cell.id === id ? { ...cell, source } : cell)));
  }, []);

  const insertAfter = useCallback((id: string) => {
    const cell = newCell();
    setCells((current) => {
      if (current.length >= MAX_NOTEBOOK_CELLS) return current;
      const index = current.findIndex((candidate) => candidate.id === id);
      const next = [...current];
      next.splice(index < 0 ? current.length : index + 1, 0, cell);
      return next;
    });
    setFocusId(cell.id);
  }, []);

  const moveCell = useCallback((id: string, direction: -1 | 1) => {
    setCells((current) => {
      const index = current.findIndex((cell) => cell.id === id);
      const target = index + direction;
      if (index < 0 || target < 0 || target >= current.length) return current;
      const next = [...current];
      const [moved] = next.splice(index, 1);
      next.splice(target, 0, moved);
      return next;
    });
  }, []);

  const removeCell = useCallback((id: string) => {
    setCells((current) => {
      const next = current.filter((cell) => cell.id !== id);
      return next.length ? next : [newCell()];
    });
  }, []);

  const addLine = () => {
    if (cells.length >= MAX_NOTEBOOK_CELLS) return;
    const cell = newCell();
    setCells((current) => [...current, cell]);
    setFocusId(cell.id);
  };

  const clearSheet = () => {
    const fresh = newCell();
    setCells([fresh]);
    setFocusId(fresh.id);
  };

  const definitions = Object.keys(run.variables);
  const functionNames = run.functions.map((fn) => `${fn.name}(${fn.params.join(", ")})`);

  return (
    <div className="stack">
      <Card
        title="Notebook"
        hint={
          <span className="row" style={{ gap: 6 }}>
            <button className="btn btn-sm" type="button" onClick={addLine} disabled={cells.length >= MAX_NOTEBOOK_CELLS}>
              Add line
            </button>
            <button className="btn btn-sm btn-ghost" type="button" onClick={clearSheet}>
              Clear
            </button>
          </span>
        }
      >
        <p className="small muted" style={{ marginTop: 0 }}>
          Each line evaluates in order against the shared workspace. Reference earlier results with{" "}
          <code className="mono">#3</code> or <code className="mono">ans</code>; define variables with{" "}
          <code className="mono">k = 5</code> and functions with <code className="mono">f(x) = x^3 - 2*x</code>.
          Enter adds a line, Shift+Enter wraps.
        </p>

        {run.capped ? (
          <Note tone="warn">
            The sheet is limited to {MAX_NOTEBOOK_CELLS} lines; later lines are not evaluated.
          </Note>
        ) : null}
        {notice ? <Note tone="warn">{notice}</Note> : null}

        <div className="stack" style={{ gap: 8, marginTop: 8 }}>
          {run.lines.map((line) => (
            <LineRow
              key={line.id}
              line={line}
              canMoveUp={line.index > 1}
              canMoveDown={line.index < run.lines.length}
              onChange={(source) => updateCell(line.id, source)}
              onEnter={() => insertAfter(line.id)}
              onMove={(direction) => moveCell(line.id, direction)}
              onRemove={() => removeCell(line.id)}
              focusRef={(node) => {
                if (node) focusRefs.current.set(line.id, node);
                else focusRefs.current.delete(line.id);
              }}
            />
          ))}
        </div>

        <div className="row" style={{ marginTop: 10, gap: 8, flexWrap: "wrap" }}>
          <span className="small muted">
            {cells.length} / {MAX_NOTEBOOK_CELLS} lines
          </span>
          {definitions.length ? <span className="chip">variables: {definitions.join(", ")}</span> : null}
          {functionNames.length ? <span className="chip">functions: {functionNames.join(", ")}</span> : null}
        </div>
      </Card>
    </div>
  );
}
