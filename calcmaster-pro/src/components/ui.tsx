// Small presentational primitives shared by every panel.

import type { ReactNode } from "react";

export function Panel({
  title,
  subtitle,
  children,
  actions
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2 className="panel-title">{title}</h2>
          {subtitle ? <p className="panel-sub">{subtitle}</p> : null}
        </div>
        {actions ? <div className="row">{actions}</div> : null}
      </div>
      {children}
    </section>
  );
}

export function Card({
  title,
  hint,
  children,
  className = ""
}: {
  title?: string;
  hint?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`card ${className}`}>
      {title ? (
        <h3 className="card-title">
          <span>{title}</span>
          {hint ? <span className="hint">{hint}</span> : null}
        </h3>
      ) : null}
      {children}
    </div>
  );
}

export function Field({
  label,
  hint,
  children
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint ? <span className="small muted">{hint}</span> : null}
    </label>
  );
}

export function Segmented<T extends string>({
  value,
  options,
  onChange
}: {
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="segmented" role="group">
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          className="seg-btn"
          aria-pressed={value === opt.value}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

export function Note({
  tone = "info",
  children
}: {
  tone?: "info" | "warn" | "danger" | "ok";
  children: ReactNode;
}) {
  const cls =
    tone === "warn"
      ? "note note-warn"
      : tone === "danger"
        ? "note note-danger"
        : tone === "ok"
          ? "note note-ok"
          : "note";
  return <div className={cls}>{children}</div>;
}

export function Stat({
  label,
  value,
  note
}: {
  label: string;
  value: ReactNode;
  note?: ReactNode;
}) {
  return (
    <div className="form-item">
      <dl style={{ margin: 0 }}>
        <dt>{label}</dt>
        <dd>{value}</dd>
      </dl>
      {note ? (
        <div className="small muted" style={{ marginTop: 4 }}>
          {note}
        </div>
      ) : null}
    </div>
  );
}

export function Table({
  head,
  rows
}: {
  head: string[];
  rows: (string | number | ReactNode)[][];
}) {
  return (
    <table className="table">
      <thead>
        <tr>
          {head.map((h) => (
            <th key={h}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            {row.map((cell, j) => (
              <td key={j} className={j === 0 ? "strong" : ""}>
                {cell}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
