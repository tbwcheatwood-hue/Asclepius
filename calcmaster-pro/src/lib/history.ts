// History entries for the calculator.

import type { Cx } from "./complex";

export interface HistoryEntry {
  id: string;
  expression: string;
  display: string;
  value: Cx;
  at: number;
}

const KEY = "calcmaster.history";
const LIMIT = 60;

export function loadHistory(): HistoryEntry[] {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((e): e is HistoryEntry => Boolean(e && typeof e.expression === "string"))
      .slice(0, LIMIT);
  } catch {
    return [];
  }
}

export function saveHistory(entries: HistoryEntry[]): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(entries.slice(0, LIMIT)));
  } catch {
    // Storage may be unavailable or full; history is a convenience only.
  }
}

export const newId = (): string =>
  `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
