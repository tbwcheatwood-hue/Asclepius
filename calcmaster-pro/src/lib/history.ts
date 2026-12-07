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

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/**
 * A stored entry is only usable if every field the UI reads survived. Older
 * builds wrote partial rows, and a corrupted row used to render "undefined".
 */
function isHistoryEntry(candidate: unknown): candidate is HistoryEntry {
  if (!candidate || typeof candidate !== "object") return false;
  const entry = candidate as Record<string, unknown>;
  const value = entry.value as { re?: unknown; im?: unknown } | null | undefined;
  return (
    typeof entry.id === "string" &&
    typeof entry.expression === "string" &&
    entry.expression.trim().length > 0 &&
    typeof entry.display === "string" &&
    isFiniteNumber(entry.at) &&
    !!value &&
    isFiniteNumber(value.re) &&
    isFiniteNumber(value.im)
  );
}

export function loadHistory(): HistoryEntry[] {
  let raw: string | null = null;
  try {
    raw = localStorage.getItem(KEY);
  } catch {
    // Storage can be blocked entirely (private mode, disabled cookies).
    return [];
  }
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(isHistoryEntry).slice(0, LIMIT);
  } catch {
    // Corrupted JSON: keep the app running, and drop the unreadable payload so
    // the next save starts from a clean slate.
    try {
      localStorage.removeItem(KEY);
    } catch {
      /* nothing else we can do */
    }
    return [];
  }
}

export function saveHistory(entries: HistoryEntry[]): void {
  const attempt = (list: HistoryEntry[]): boolean => {
    try {
      localStorage.setItem(KEY, JSON.stringify(list));
      return true;
    } catch {
      return false;
    }
  };

  if (attempt(entries.slice(0, LIMIT))) return;
  // Quota exceeded: keep the most recent half, then a quarter, until it fits.
  // Silently dropping the whole history loses entries a shorter list keeps.
  for (let keep = Math.floor(entries.length / 2); keep >= 1; keep = Math.floor(keep / 2)) {
    if (attempt(entries.slice(0, keep))) return;
  }
}

export const newId = (): string =>
  `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
