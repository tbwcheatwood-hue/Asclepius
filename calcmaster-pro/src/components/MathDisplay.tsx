// Typeset maths for the calculator, notebook and analysis panels.
//
// KaTeX renders the expression; a raw toggle shows the source text, and both
// the LaTeX and the plain source can be copied. Rendering never evaluates the
// expression, so it is safe for partial or invalid input.

import { useEffect, useMemo, useRef, useState } from "react";
import katex from "katex";
import "katex/dist/katex.min.css";
import { toLatex } from "../lib/latex";

type CopyKind = "latex" | "plain" | null;

export function MathDisplay({
  source,
  latex,
  label,
  className = ""
}: {
  source: string;
  /** Pre-computed LaTeX. Falls back to converting `source` when omitted. */
  latex?: string;
  label?: string;
  className?: string;
}) {
  const [raw, setRaw] = useState(false);
  const [copied, setCopied] = useState<CopyKind>(null);
  const [copyProblem, setCopyProblem] = useState("");
  const timerRef = useRef<number | null>(null);

  const tex = useMemo(() => latex ?? toLatex(source), [latex, source]);

  const rendered = useMemo(() => {
    try {
      return {
        ok: true as const,
        html: katex.renderToString(tex, {
          throwOnError: false,
          displayMode: false,
          strict: false,
          trust: false,
          output: "html"
        })
      };
    } catch (error) {
      return {
        ok: false as const,
        message: error instanceof Error ? error.message : "KaTeX could not render this expression."
      };
    }
  }, [tex]);

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    },
    []
  );

  const flash = (kind: CopyKind, problem = "") => {
    setCopied(kind);
    setCopyProblem(problem);
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      setCopied(null);
      setCopyProblem("");
    }, 2200);
  };

  const legacyCopy = (text: string): boolean => {
    try {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      area.remove();
      return ok;
    } catch {
      // The caller reports "copy unavailable" to the user.
      return false;
    }
  };

  const copy = async (text: string, kind: Exclude<CopyKind, null>) => {
    try {
      if (!navigator.clipboard) throw new Error("clipboard API unavailable");
      await navigator.clipboard.writeText(text);
      flash(kind);
      return;
    } catch {
      // Permission denied or no secure context: try the legacy selection path.
    }
    const copiedLegacy = legacyCopy(text);
    flash(copiedLegacy ? kind : null, copiedLegacy ? "" : "Copy unavailable — select the text manually.");
  };

  return (
    <div className={className} style={{ display: "grid", gap: 8 }}>
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <span className="small muted">{label ?? "Typeset"}</span>
        <span className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <button
            className="btn btn-sm btn-ghost"
            type="button"
            onClick={() => setRaw((current) => !current)}
            aria-pressed={raw}
          >
            {raw ? "Typeset" : "Raw"}
          </button>
          <button className="btn btn-sm btn-ghost" type="button" onClick={() => copy(tex, "latex")}>
            Copy LaTeX
          </button>
          <button className="btn btn-sm btn-ghost" type="button" onClick={() => copy(source, "plain")}>
            Copy text
          </button>
        </span>
      </div>

      {copied === "latex" ? <span className="chip">Copied LaTeX</span> : null}
      {copied === "plain" ? <span className="chip">Copied text</span> : null}
      {copyProblem ? (
        <span className="small" style={{ color: "var(--danger)" }}>
          {copyProblem}
        </span>
      ) : null}

      {raw ? (
        <code className="mono small" style={{ whiteSpace: "pre-wrap", overflowX: "auto" }}>
          {source}
        </code>
      ) : rendered.ok ? (
        <div
          style={{ overflowX: "auto", padding: "2px 0" }}
          // KaTeX output is generated locally from escaped LaTeX with trust:false.
          dangerouslySetInnerHTML={{ __html: rendered.html }}
        />
      ) : (
        <div className="small" style={{ color: "var(--danger)" }}>
          {rendered.message}
        </div>
      )}
    </div>
  );
}
