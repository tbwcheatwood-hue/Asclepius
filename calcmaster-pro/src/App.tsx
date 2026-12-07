// CalcMaster Pro shell: settings, navigation, workspaces and persistence.

import { useEffect, useMemo, useState } from "react";
import { Calculator } from "./components/Calculator";
import { CalculusPanel } from "./components/CalculusPanel";
import { CommandPalette, type PaletteCommand } from "./components/CommandPalette";
import { ComplexPanel } from "./components/ComplexPanel";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { Graph2DPanel } from "./components/Graph2DPanel";
import { Graph3DPanel } from "./components/Graph3DPanel";
import { LogicPanel } from "./components/LogicPanel";
import { MatrixPanel } from "./components/MatrixPanel";
import { NotebookPanel } from "./components/NotebookPanel";
import { ProgrammerPanel } from "./components/ProgrammerPanel";
import { StatsPanel } from "./components/StatsPanel";
import { UnitsPanel } from "./components/UnitsPanel";
import { WorkspacePanel } from "./components/WorkspacePanel";
import { Segmented } from "./components/ui";
import type { Cx } from "./lib/complex";
import type { AngleMode } from "./lib/expr";
import { formatComplex } from "./lib/format";
import type { HistoryEntry } from "./lib/history";
import { loadHistory, newId, saveHistory } from "./lib/history";
import { applyPanelState, collectPanelState } from "./lib/panelState";
import { openTextFile, saveFile } from "./lib/save";
import {
  NOTEBOOK_STORAGE_KEY,
  applyWorkspaceDocument,
  emptyDocument,
  parseWorkspaceDocument,
  patchWorkspace,
  setVariable,
  type WorkspaceDocument
} from "./lib/workspace";
import { useWorkspace } from "./lib/useWorkspace";

type TabId =
  | "calculator"
  | "graph2d"
  | "graph3d"
  | "notebook"
  | "calculus"
  | "matrix"
  | "stats"
  | "complex"
  | "programmer"
  | "units"
  | "logic"
  | "symbols";

const TABS: { id: TabId; label: string; icon: string; group: string }[] = [
  { id: "calculator", label: "Calculator", icon: "=", group: "Compute" },
  { id: "graph2d", label: "Graphing", icon: "ƒ", group: "Compute" },
  { id: "graph3d", label: "3D Surface", icon: "◊", group: "Compute" },
  { id: "notebook", label: "Notebook", icon: "▤", group: "Compute" },
  { id: "calculus", label: "Calculus", icon: "∫", group: "Analysis" },
  { id: "matrix", label: "Matrices", icon: "▦", group: "Analysis" },
  { id: "stats", label: "Statistics", icon: "x̄", group: "Analysis" },
  { id: "complex", label: "Complex", icon: "ℂ", group: "Analysis" },
  { id: "programmer", label: "Programmer", icon: "⌗", group: "Analysis" },
  { id: "units", label: "Units", icon: "↔", group: "Reference" },
  { id: "logic", label: "Logic & Sets", icon: "⊻", group: "Reference" },
  { id: "symbols", label: "Workspace", icon: "𝑥", group: "Reference" }
];

const SETTINGS_KEY = "calcmaster.settings";
const WORKSPACE_KEY = "calcmaster.workspace.v2";

interface StoredSettings {
  decimals: number;
  tab: TabId;
  /** Legacy: angle mode lives in the workspace since v2. */
  angleMode?: AngleMode;
}

function loadSettings(): StoredSettings {
  const fallback: StoredSettings = { decimals: 6, tab: "calculator" };
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<StoredSettings>;
    return {
      decimals:
        typeof parsed.decimals === "number" && parsed.decimals >= 0 && parsed.decimals <= 12
          ? parsed.decimals
          : fallback.decimals,
      tab: TABS.some((t) => t.id === parsed.tab) ? (parsed.tab as TabId) : fallback.tab,
      angleMode:
        parsed.angleMode === "deg" || parsed.angleMode === "grad" || parsed.angleMode === "rad"
          ? parsed.angleMode
          : undefined
    };
  } catch {
    return fallback;
  }
}

/** CODATA 2018 values offered by the command palette. */
const CONSTANTS: { name: string; label: string; value: number; unit: string }[] = [
  { name: "c", label: "Speed of light", value: 299792458, unit: "m/s" },
  { name: "h", label: "Planck constant", value: 6.62607015e-34, unit: "J·s" },
  { name: "hbar", label: "Reduced Planck constant", value: 1.054571817e-34, unit: "J·s" },
  { name: "G", label: "Gravitational constant", value: 6.6743e-11, unit: "m³/(kg·s²)" },
  { name: "kB", label: "Boltzmann constant", value: 1.380649e-23, unit: "J/K" },
  { name: "NA", label: "Avogadro constant", value: 6.02214076e23, unit: "1/mol" },
  { name: "qe", label: "Elementary charge", value: 1.602176634e-19, unit: "C" },
  { name: "eps0", label: "Vacuum permittivity", value: 8.8541878128e-12, unit: "F/m" },
  { name: "mu0", label: "Vacuum permeability", value: 1.25663706212e-6, unit: "N/A²" },
  { name: "me", label: "Electron mass", value: 9.1093837015e-31, unit: "kg" },
  { name: "mp", label: "Proton mass", value: 1.67262192369e-27, unit: "kg" },
  { name: "Rgas", label: "Molar gas constant", value: 8.314462618, unit: "J/(mol·K)" },
  { name: "sigma", label: "Stefan–Boltzmann constant", value: 5.670374419e-8, unit: "W/(m²·K⁴)" }
];

function validHistory(raw: unknown): HistoryEntry[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((candidate): candidate is HistoryEntry => {
      if (!candidate || typeof candidate !== "object") return false;
      const row = candidate as Partial<HistoryEntry>;
      return (
        typeof row.id === "string" &&
        typeof row.expression === "string" &&
        row.expression.trim().length > 0 &&
        typeof row.display === "string" &&
        typeof row.at === "number" &&
        !!row.value &&
        Number.isFinite(row.value.re) &&
        Number.isFinite(row.value.im)
      );
    })
    .slice(0, 60);
}

function readNotebookCells(): { id: string; source: string }[] {
  try {
    const raw = localStorage.getItem(NOTEBOOK_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (cell): cell is { id: string; source: string } =>
          !!cell &&
          typeof cell === "object" &&
          typeof (cell as { id?: unknown }).id === "string" &&
          typeof (cell as { source?: unknown }).source === "string"
      )
      .slice(0, 200);
  } catch {
    // Unreadable storage: export the rest of the workspace without the sheet.
    return [];
  }
}

function writeNotebookCells(cells: { id: string; source: string }[]): void {
  try {
    localStorage.setItem(NOTEBOOK_STORAGE_KEY, JSON.stringify(cells.slice(0, 200)));
  } catch {
    // Quota exceeded: the notebook keeps its in-memory copy.
  }
}

const slug = (name: string): string =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40) || "workspace";

export function App() {
  const initial = useMemo(loadSettings, []);
  const workspace = useWorkspace();
  const [tab, setTab] = useState<TabId>(initial.tab);
  const [decimals, setDecimals] = useState(initial.decimals);
  const [history, setHistory] = useState<HistoryEntry[]>(() => loadHistory());
  const [ans, setAns] = useState(0);
  const [message, setMessage] = useState("");
  const [paletteOpen, setPaletteOpen] = useState(false);

  const angleMode = workspace.angleMode;
  const setAngleMode = (mode: AngleMode) => patchWorkspace({ angleMode: mode });

  const display = useMemo(() => ({ decimals, notation: "auto" as const }), [decimals]);

  useEffect(() => {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify({ decimals, tab }));
    } catch {
      // Settings persistence is best-effort.
    }
  }, [decimals, tab]);

  // A settings file from v1 kept the angle mode here; adopt it once.
  useEffect(() => {
    if (!initial.angleMode) return;
    let hasWorkspace = false;
    try {
      hasWorkspace = localStorage.getItem(WORKSPACE_KEY) !== null;
    } catch {
      hasWorkspace = true;
    }
    if (!hasWorkspace) patchWorkspace({ angleMode: initial.angleMode });
  }, [initial.angleMode]);

  useEffect(() => {
    saveHistory(history);
  }, [history]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const commit = (expression: string, value: Cx) => {
    const entry: HistoryEntry = {
      id: newId(),
      expression,
      display: formatComplex(value, display),
      value,
      at: Date.now()
    };
    setHistory((current) => [entry, ...current].slice(0, 60));
    if (value.im === 0 && Number.isFinite(value.re)) setAns(value.re);
  };

  const handleExport = async () => {
    const document: WorkspaceDocument = {
      ...emptyDocument(),
      savedAt: new Date().toISOString(),
      workspace: { ...workspace },
      history,
      notebook: { cells: readNotebookCells() },
      ...collectPanelState()
    };
    try {
      const result = await saveFile(
        `calcmaster-${slug(workspace.name)}.calcmaster.json`,
        JSON.stringify(document, null, 2)
      );
      setMessage(result === "cancelled" ? "Export cancelled." : "Workspace exported.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Export failed.");
    }
  };

  const handleImport = async () => {
    try {
      const file = await openTextFile({ extensions: ["json"] });
      if (!file) {
        setMessage("Import cancelled.");
        return;
      }
      let raw: unknown;
      try {
        raw = JSON.parse(file.text);
      } catch {
        setMessage(`${file.name} is not valid JSON.`);
        return;
      }
      const parsed = parseWorkspaceDocument(raw);
      if (!parsed.ok) {
        setMessage(parsed.error);
        return;
      }
      const document = parsed.document;
      applyWorkspaceDocument(document);
      setHistory(validHistory(document.history));
      writeNotebookCells(document.notebook.cells);
      applyPanelState(document);
      setMessage(`Loaded "${document.workspace.name}". Graph and matrix tabs restore their state when opened.`);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Import failed.");
    }
  };

  const recall = (expression: string) => {
    setTab("calculator");
    window.dispatchEvent(new CustomEvent("calcmaster:reuse", { detail: expression }));
  };

  const commands: PaletteCommand[] = [
    ...TABS.map((item) => ({
      id: `tab-${item.id}`,
      label: `Go to ${item.label}`,
      group: "Navigate",
      keywords: [item.id, item.group.toLowerCase()],
      run: () => setTab(item.id)
    })),
    ...CONSTANTS.map((constant) => ({
      id: `constant-${constant.name}`,
      label: `Insert ${constant.name} — ${constant.label}`,
      group: "Constants",
      hint: `${constant.value} ${constant.unit}`,
      keywords: [constant.name, constant.label, "codata"],
      run: () => {
        const stored = setVariable(constant.name, constant.value);
        setMessage(
          stored
            ? `${constant.name} = ${constant.value} added to the workspace.`
            : `Could not store ${constant.name}.`
        );
        recall(constant.name);
      }
    })),
    {
      id: "precision-toggle",
      label:
        workspace.precision === "high"
          ? "Switch to binary64 precision"
          : "Switch to high precision",
      group: "Workspace",
      run: () => patchWorkspace({ precision: workspace.precision === "high" ? "f64" : "high" })
    },
    {
      id: "workspace-export",
      label: "Export workspace (.calcmaster.json)",
      group: "Workspace",
      keywords: ["save", "download", "backup"],
      run: () => {
        void handleExport();
      }
    },
    {
      id: "workspace-import",
      label: "Import workspace (.calcmaster.json)",
      group: "Workspace",
      keywords: ["load", "open", "restore"],
      run: () => {
        void handleImport();
      }
    },
    {
      id: "units-convert",
      label: "Convert units",
      group: "Tools",
      run: () => setTab("units")
    },
    ...history.slice(0, 12).map((entry) => ({
      id: `history-${entry.id}`,
      label: `Recall ${entry.expression}`,
      group: "History",
      hint: entry.display,
      run: () => recall(entry.expression)
    }))
  ];

  const groups = [...new Set(TABS.map((t) => t.group))];
  const activeTab = TABS.find((t) => t.id === tab) ?? TABS[0];
  const angleLabel = angleMode === "deg" ? "degrees" : angleMode === "grad" ? "gradians" : "radians";

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">Σ</span>
          <div>
            <h1>CalcMaster Pro</h1>
            <p>Scientific workbench · offline · cross-platform</p>
          </div>
        </div>

        <div className="topbar-controls">
          <div className="control">
            <span>Angle</span>
            <Segmented
              value={angleMode}
              options={[
                { value: "rad" as AngleMode, label: "RAD" },
                { value: "deg" as AngleMode, label: "DEG" },
                { value: "grad" as AngleMode, label: "GRAD" }
              ]}
              onChange={setAngleMode}
            />
          </div>
          <label className="control">
            <span>Places</span>
            <select
              className="select"
              style={{ width: 78, padding: "6px 8px" }}
              value={decimals}
              onChange={(e) => setDecimals(Number(e.target.value))}
            >
              {[0, 2, 4, 6, 8, 10, 12].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="chip"
            onClick={() =>
              patchWorkspace({ precision: workspace.precision === "high" ? "f64" : "high" })
            }
            title="Toggle 40-digit decimal arithmetic for the calculator, notebook and calculus"
          >
            {workspace.precision === "high" ? "high precision" : "binary64"}
          </button>
          <span className="chip">v2.0.0</span>
          {message ? (
            <span className="chip" role="status" title={message} style={{ maxWidth: 320, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {message}
            </span>
          ) : null}
        </div>
      </header>

      <div className="body">
        <nav className="rail" aria-label="Sections">
          {groups.map((group) => (
            <div key={group}>
              <div className="rail-group">{group}</div>
              {TABS.filter((t) => t.group === group).map((item) => (
                <button
                  key={item.id}
                  className="rail-item"
                  aria-current={tab === item.id ? "page" : undefined}
                  onClick={() => setTab(item.id)}
                  type="button"
                >
                  <span className="rail-icon">{item.icon}</span>
                  <span>{item.label}</span>
                </button>
              ))}
            </div>
          ))}
        </nav>

        <main className="workspace">
          {/* Keyed by tab so switching sections clears a crashed panel. */}
          <ErrorBoundary key={tab} label={activeTab.label}>
            {tab === "calculator" && (
              <Calculator
                angleMode={angleMode}
                display={display}
                ans={ans}
                history={history}
                onCommit={commit}
                onSelectHistory={recall}
                onClearHistory={() => setHistory([])}
              />
            )}
            {tab === "graph2d" && <Graph2DPanel angleMode={angleMode} display={display} />}
            {tab === "graph3d" && <Graph3DPanel angleMode={angleMode} />}
            {tab === "notebook" && <NotebookPanel />}
            {tab === "calculus" && <CalculusPanel angleMode={angleMode} />}
            {tab === "matrix" && <MatrixPanel />}
            {tab === "stats" && <StatsPanel display={display} />}
            {tab === "complex" && <ComplexPanel angleMode={angleMode} display={display} />}
            {tab === "programmer" && <ProgrammerPanel />}
            {tab === "units" && <UnitsPanel display={display} />}
            {tab === "logic" && <LogicPanel />}
            {tab === "symbols" && (
              <WorkspacePanel
                onExport={() => {
                  void handleExport();
                }}
                onImport={() => {
                  void handleImport();
                }}
              />
            )}
          </ErrorBoundary>
        </main>
      </div>

      <footer className="statusbar">
        <span>
          {activeTab.label} · {angleLabel} · {decimals} decimal places · {workspace.name}
        </span>
        <span>
          {workspace.precision === "high"
            ? "High precision: 40-digit decimal arithmetic"
            : "Numeric engine: IEEE-754 binary64"}{" "}
          · Ctrl/⌘K for commands · results are local, nothing is uploaded
        </span>
      </footer>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} commands={commands} />
    </div>
  );
}
