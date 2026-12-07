// CalcMaster Pro shell: settings, navigation and persistence.

import { useEffect, useMemo, useState } from "react";
import { Calculator } from "./components/Calculator";
import { CalculusPanel } from "./components/CalculusPanel";
import { ComplexPanel } from "./components/ComplexPanel";
import { Graph2DPanel } from "./components/Graph2DPanel";
import { Graph3DPanel } from "./components/Graph3DPanel";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { LogicPanel } from "./components/LogicPanel";
import { MatrixPanel } from "./components/MatrixPanel";
import { StatsPanel } from "./components/StatsPanel";
import { UnitsPanel } from "./components/UnitsPanel";
import { Segmented } from "./components/ui";
import type { Cx } from "./lib/complex";
import type { AngleMode } from "./lib/expr";
import { formatComplex } from "./lib/format";
import type { HistoryEntry } from "./lib/history";
import { loadHistory, newId, saveHistory } from "./lib/history";

type TabId =
  | "calculator"
  | "graph2d"
  | "graph3d"
  | "calculus"
  | "matrix"
  | "stats"
  | "complex"
  | "units"
  | "logic";

const TABS: { id: TabId; label: string; icon: string; group: string }[] = [
  { id: "calculator", label: "Calculator", icon: "=", group: "Compute" },
  { id: "graph2d", label: "Graphing", icon: "ƒ", group: "Compute" },
  { id: "graph3d", label: "3D Surface", icon: "◊", group: "Compute" },
  { id: "calculus", label: "Calculus", icon: "∫", group: "Analysis" },
  { id: "matrix", label: "Matrices", icon: "▦", group: "Analysis" },
  { id: "stats", label: "Statistics", icon: "x̄", group: "Analysis" },
  { id: "complex", label: "Complex", icon: "ℂ", group: "Analysis" },
  { id: "units", label: "Units", icon: "↔", group: "Reference" },
  { id: "logic", label: "Logic & Sets", icon: "⊻", group: "Reference" }
];

const SETTINGS_KEY = "calcmaster.settings";

interface StoredSettings {
  angleMode: AngleMode;
  decimals: number;
  tab: TabId;
}

function loadSettings(): StoredSettings {
  const fallback: StoredSettings = { angleMode: "rad", decimals: 6, tab: "calculator" };
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<StoredSettings>;
    return {
      angleMode: parsed.angleMode === "deg" || parsed.angleMode === "rad" ? parsed.angleMode : fallback.angleMode,
      decimals:
        typeof parsed.decimals === "number" && parsed.decimals >= 0 && parsed.decimals <= 12
          ? parsed.decimals
          : fallback.decimals,
      tab: TABS.some((t) => t.id === parsed.tab) ? (parsed.tab as TabId) : fallback.tab
    };
  } catch {
    return fallback;
  }
}

export function App() {
  const initial = useMemo(loadSettings, []);
  const [tab, setTab] = useState<TabId>(initial.tab);
  const [angleMode, setAngleMode] = useState<AngleMode>(initial.angleMode);
  const [decimals, setDecimals] = useState(initial.decimals);
  const [history, setHistory] = useState<HistoryEntry[]>(() => loadHistory());
  const [ans, setAns] = useState(0);

  const display = useMemo(() => ({ decimals, notation: "auto" as const }), [decimals]);

  useEffect(() => {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify({ angleMode, decimals, tab }));
    } catch {
      // Settings persistence is best-effort.
    }
  }, [angleMode, decimals, tab]);

  useEffect(() => {
    saveHistory(history);
  }, [history]);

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

  const groups = [...new Set(TABS.map((t) => t.group))];
  const activeTab = TABS.find((t) => t.id === tab) ?? TABS[0];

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
                { value: "deg" as AngleMode, label: "DEG" }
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
          <span className="chip">v1.0.0</span>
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
              onSelectHistory={(expression) => {
                setTab("calculator");
                window.dispatchEvent(new CustomEvent("calcmaster:reuse", { detail: expression }));
              }}
              onClearHistory={() => setHistory([])}
            />
          )}
          {tab === "graph2d" && <Graph2DPanel angleMode={angleMode} display={display} />}
          {tab === "graph3d" && <Graph3DPanel angleMode={angleMode} />}
          {tab === "calculus" && <CalculusPanel angleMode={angleMode} />}
          {tab === "matrix" && <MatrixPanel />}
          {tab === "stats" && <StatsPanel display={display} />}
          {tab === "complex" && <ComplexPanel angleMode={angleMode} display={display} />}
          {tab === "units" && <UnitsPanel display={display} />}
            {tab === "logic" && <LogicPanel />}
          </ErrorBoundary>
        </main>
      </div>

      <footer className="statusbar">
        <span>
          {activeTab.label} · {angleMode === "deg" ? "degrees" : "radians"} · {decimals} decimal places
        </span>
        <span>Numeric engine: IEEE-754 binary64 · results are local, nothing is uploaded</span>
      </footer>
    </div>
  );
}
