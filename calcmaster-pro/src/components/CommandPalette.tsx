// Keyboard-first command palette (Ctrl/Cmd+K).
//
// The palette only presents and filters the commands it is given; running a
// command is the caller's job, so panels stay in charge of their own actions.

import { useEffect, useMemo, useRef, useState } from "react";

export interface PaletteCommand {
  id: string;
  label: string;
  group: string;
  hint?: string;
  keywords?: string[];
  run: () => void;
}

function subsequence(haystack: string, needle: string): boolean {
  let index = 0;
  for (const character of needle) {
    index = haystack.indexOf(character, index);
    if (index < 0) return false;
    index += 1;
  }
  return true;
}

function matches(command: PaletteCommand, query: string): boolean {
  if (!query) return true;
  const haystack = [
    command.label,
    command.group,
    command.hint ?? "",
    ...(command.keywords ?? [])
  ]
    .join(" ")
    .toLowerCase();
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.every((token) => haystack.includes(token))) return true;
  return tokens.length === 1 ? subsequence(haystack, tokens[0]) : false;
}

export function CommandPalette({
  open,
  onClose,
  commands
}: {
  open: boolean;
  onClose: () => void;
  commands: PaletteCommand[];
}) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const rowRefs = useRef(new Map<string, HTMLButtonElement>());

  const groups = useMemo(() => {
    const filtered = commands.filter((command) => matches(command, query));
    const order: string[] = [];
    const byGroup = new Map<string, PaletteCommand[]>();
    for (const command of filtered) {
      if (!byGroup.has(command.group)) {
        byGroup.set(command.group, []);
        order.push(command.group);
      }
      byGroup.get(command.group)!.push(command);
    }
    return { order, byGroup, flat: filtered };
  }, [commands, query]);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    const timer = window.setTimeout(() => inputRef.current?.focus(), 0);
    return () => window.clearTimeout(timer);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open]);

  useEffect(() => {
    setActiveIndex((index) => (index >= groups.flat.length ? 0 : index));
  }, [groups.flat.length]);

  useEffect(() => {
    if (!open) return;
    const active = groups.flat[activeIndex];
    if (!active) return;
    const node = rowRefs.current.get(active.id);
    if (node) node.scrollIntoView({ block: "nearest" });
  }, [activeIndex, groups.flat, open]);

  if (!open) return null;

  const runCommand = (command: PaletteCommand) => {
    onClose();
    command.run();
  };

  type PaletteKeyEvent = {
    key: string;
    shiftKey: boolean;
    preventDefault: () => void;
    stopPropagation: () => void;
  };

  const handleKeyDown = (event: PaletteKeyEvent) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (groups.flat.length) {
        setActiveIndex((index) => (index + 1) % groups.flat.length);
      }
      return;
    }
    if (event.key === "ArrowUp") {
      event.preventDefault();
      if (groups.flat.length) {
        setActiveIndex((index) => (index - 1 + groups.flat.length) % groups.flat.length);
      }
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      setActiveIndex(0);
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      setActiveIndex(Math.max(0, groups.flat.length - 1));
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      const command = groups.flat[activeIndex];
      if (command) runCommand(command);
      return;
    }
    if (event.key === "Tab") {
      // Keep focus inside the dialog.
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>(
        "input, button:not([disabled])"
      );
      if (!focusable || focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  };

  let runningIndex = -1;

  return (
    <div
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 60,
        display: "flex",
        alignItems: "flex-start",
        justifyContent: "center",
        paddingTop: "12vh",
        background: "rgba(0, 0, 0, 0.55)",
        backdropFilter: "blur(2px)"
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        onKeyDown={handleKeyDown}
        style={{
          width: "min(620px, calc(100vw - 32px))",
          maxHeight: "70vh",
          display: "flex",
          flexDirection: "column",
          background: "var(--panel)",
          border: "1px solid var(--line)",
          borderRadius: 12,
          boxShadow: "0 24px 60px rgba(0, 0, 0, 0.45)",
          overflow: "hidden"
        }}
      >
        <div style={{ padding: 12, borderBottom: "1px solid var(--line)" }}>
          <input
            ref={inputRef}
            className="input"
            value={query}
            placeholder="Type a command, constant or panel…"
            aria-label="Search commands"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-results"
            aria-activedescendant={groups.flat[activeIndex] ? `palette-${groups.flat[activeIndex].id}` : undefined}
            onChange={(event) => {
              setQuery(event.target.value.slice(0, 80));
              setActiveIndex(0);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter") {
                handleKeyDown(event);
              }
            }}
          />
        </div>

        <div id="palette-results" role="listbox" className="scroll-y" style={{ overflowY: "auto", padding: 6 }}>
          {groups.flat.length === 0 ? (
            <div className="small muted" style={{ padding: 12 }}>
              No command matches “{query}”.
            </div>
          ) : (
            groups.order.map((group) => (
              <div key={group}>
                <div
                  className="small muted"
                  style={{ padding: "8px 10px 4px", textTransform: "uppercase", letterSpacing: "0.06em" }}
                >
                  {group}
                </div>
                {groups.byGroup.get(group)!.map((command) => {
                  runningIndex += 1;
                  const index = runningIndex;
                  const active = index === activeIndex;
                  return (
                    <button
                      key={command.id}
                      id={`palette-${command.id}`}
                      ref={(node) => {
                        if (node) rowRefs.current.set(command.id, node);
                        else rowRefs.current.delete(command.id);
                      }}
                      type="button"
                      role="option"
                      aria-selected={active}
                      onMouseMove={() => setActiveIndex(index)}
                      onClick={() => runCommand(command)}
                      style={{
                        display: "flex",
                        width: "100%",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 12,
                        padding: "8px 10px",
                        borderRadius: 8,
                        border: "1px solid transparent",
                        borderLeft: active ? "2px solid var(--accent)" : "2px solid transparent",
                        background: active ? "var(--panel-3)" : "transparent",
                        color: "var(--text)",
                        textAlign: "left",
                        cursor: "pointer",
                        font: "inherit"
                      }}
                    >
                      <span>{command.label}</span>
                      {command.hint ? <span className="small muted">{command.hint}</span> : null}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <div
          className="row small muted"
          style={{
            justifyContent: "space-between",
            padding: "8px 12px",
            borderTop: "1px solid var(--line)",
            gap: 12
          }}
        >
          <span>
            <span className="kbd">↑</span> <span className="kbd">↓</span> navigate · <span className="kbd">Enter</span> run
          </span>
          <span>
            <span className="kbd">Esc</span> close
          </span>
        </div>
      </div>
    </div>
  );
}
