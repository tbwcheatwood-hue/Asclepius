// Matrix workspace: two editable matrices and the usual decompositions.

import { useState } from "react";
import {
  Matrix,
  addM,
  determinant,
  eigen,
  formatComplexRow,
  formatMatrix,
  inverse,
  luDecompose,
  matrixPower,
  mulM,
  qrDecompose,
  qrEigen,
  rank,
  subM,
  trace,
  transpose
} from "../lib/matrix";
import { Card, Field, Note } from "./ui";

const blank = (n: number, fill = "0"): string[][] =>
  Array.from({ length: n }, () => Array.from({ length: n }, () => fill));

const seedA = (n: number): string[][] => {
  if (n === 2) return [["2", "1"], ["1", "3"]];
  if (n === 3) return [["2", "1", "0"], ["1", "2", "1"], ["0", "1", "2"]];
  return [["4", "1", "0", "0"], ["1", "4", "1", "0"], ["0", "1", "4", "1"], ["0", "0", "1", "4"]];
};

const seedB = (n: number): string[][] => {
  if (n === 2) return [["1", "0"], ["0", "1"]];
  if (n === 3) return [["1", "0", "0"], ["0", "2", "0"], ["0", "0", "3"]];
  return [["1", "0", "0", "0"], ["0", "1", "0", "0"], ["0", "0", "2", "0"], ["0", "0", "0", "2"]];
};

function parse(cells: string[][]): Matrix {
  return cells.map((row) => row.map((v) => (v.trim() === "" ? 0 : Number(v))));
}

function valid(m: Matrix): boolean {
  return m.every((row) => row.every((v) => Number.isFinite(v)));
}

interface Output {
  title: string;
  body: string;
  note?: string;
}

export function MatrixPanel() {
  const [dim, setDim] = useState(3);
  const [a, setA] = useState<string[][]>(seedA(3));
  const [b, setB] = useState<string[][]>(seedB(3));
  const [power, setPower] = useState("2");
  const [output, setOutput] = useState<Output | null>(null);

  const resize = (n: number) => {
    setDim(n);
    setA((current) => {
      const next = blank(n);
      for (let i = 0; i < Math.min(n, current.length); i++) {
        for (let j = 0; j < Math.min(n, current[i].length); j++) next[i][j] = current[i][j];
      }
      return next;
    });
    setB((current) => {
      const next = blank(n);
      for (let i = 0; i < Math.min(n, current.length); i++) {
        for (let j = 0; j < Math.min(n, current[i].length); j++) next[i][j] = current[i][j];
      }
      return next;
    });
    setOutput(null);
  };

  const edit = (
    which: "a" | "b",
    i: number,
    j: number,
    value: string,
    setter: (next: string[][]) => void,
    current: string[][]
  ) => {
    void which;
    const next = current.map((row) => row.slice());
    next[i][j] = value;
    setter(next);
  };

  const compute = (title: string, fn: (A: Matrix, B: Matrix) => Output) => {
    const A = parse(a);
    const B = parse(b);
    if (!valid(A) || !valid(B)) {
      setOutput({ title, body: "—", note: "Every cell must contain a valid number." });
      return;
    }
    try {
      setOutput(fn(A, B));
    } catch (error) {
      setOutput({
        title,
        body: "—",
        note: error instanceof Error ? error.message : "The operation failed."
      });
    }
  };

  const matrixGrid = (
    which: "a" | "b",
    cells: string[][],
    setter: (next: string[][]) => void
  ) => (
    <div
      className="matrix-grid"
      style={{ gridTemplateColumns: `repeat(${dim}, minmax(0, 1fr))` }}
    >
      {cells.map((row, i) =>
        row.map((value, j) => (
          <input
            key={`${which}-${i}-${j}`}
            className="matrix-cell"
            value={value}
            onChange={(e) => edit(which, i, j, e.target.value, setter, cells)}
            spellCheck={false}
            aria-label={`${which.toUpperCase()}${i + 1}${j + 1}`}
          />
        ))
      )}
    </div>
  );

  return (
    <div className="panel">
      <div className="columns">
        <Card title="Matrix A">
          {matrixGrid("a", a, setA)}
          <div className="row" style={{ marginTop: 10 }}>
            <button className="btn btn-sm" onClick={() => setA(blank(dim))}>
              clear
            </button>
            <button className="btn btn-sm" onClick={() => setA(seedA(dim))}>
              sample
            </button>
          </div>
        </Card>

        <Card title="Matrix B">
          {matrixGrid("b", b, setB)}
          <div className="row" style={{ marginTop: 10 }}>
            <button className="btn btn-sm" onClick={() => setB(blank(dim))}>
              clear
            </button>
            <button className="btn btn-sm" onClick={() => setB(seedB(dim))}>
              identity-ish
            </button>
          </div>
        </Card>
      </div>

      <Card title="Operations" hint="square matrices up to 4 × 4">
        <div className="row" style={{ marginBottom: 10 }}>
          <Field label="Dimension">
            <select className="select" value={dim} onChange={(e) => resize(Number(e.target.value))}>
              <option value={2}>2 × 2</option>
              <option value={3}>3 × 3</option>
              <option value={4}>4 × 4</option>
            </select>
          </Field>
        </div>
        <div className="row">
          <button
            className="btn btn-sm"
            onClick={() => compute("A + B", (A, Bm) => ({ title: "A + B", body: formatMatrix(addM(A, Bm)) }))}
          >
            A + B
          </button>
          <button
            className="btn btn-sm"
            onClick={() => compute("A − B", (A, Bm) => ({ title: "A − B", body: formatMatrix(subM(A, Bm)) }))}
          >
            A − B
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("A × B", (A, Bm) => ({
                title: "A × B",
                body: formatMatrix(mulM(A, Bm)),
                note: "Row i of A dotted with column j of B."
              }))
            }
          >
            A × B
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("det A", (A) => ({
                title: "det A",
                body: String(Number(determinant(A).toPrecision(12))),
                note:
                  determinant(A) === 0
                    ? "A is singular: its columns are linearly dependent and it has no inverse."
                    : "Computed by LU decomposition with partial pivoting."
              }))
            }
          >
            det A
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("A⁻¹", (A) => {
                const inv = inverse(A);
                if (!inv) throw new Error("A is singular, so it has no inverse.");
                return {
                  title: "A⁻¹",
                  body: formatMatrix(inv),
                  note: "Gauss–Jordan elimination on [A | I]."
                };
              })
            }
          >
            inverse
          </button>
          <button
            className="btn btn-sm"
            onClick={() => compute("Aᵀ", (A) => ({ title: "Aᵀ", body: formatMatrix(transpose(A)) }))}
          >
            transpose
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("rank A", (A) => ({
                title: "rank A",
                body: String(rank(A)),
                note: "Number of pivots in the reduced row-echelon form."
              }))
            }
          >
            rank
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("trace A", (A) => ({ title: "trace A", body: String(Number(trace(A).toPrecision(12))) }))
            }
          >
            trace
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("eigen A", (A) => {
                const result = eigen(A);
                const lines = result.eigenvalues.map((lambda, index) => {
                  const value =
                    lambda.im === 0
                      ? `λ${index + 1} = ${Number(lambda.re.toPrecision(10))}`
                      : `λ${index + 1} = ${formatComplexRow([lambda]).trim()}`;
                  return `${value}\n  v${index + 1} = [ ${formatComplexRow(result.vectors[index])} ]`;
                });
                return {
                  title: "eigen A",
                  body: lines.join("\n"),
                  note: result.note
                };
              })
            }
          >
            eigenvalues
          </button>
        </div>

        <div className="row" style={{ marginTop: 10 }}>
          <Field label="A^n">
            <input
              className="input"
              style={{ width: 84 }}
              value={power}
              onChange={(e) => setPower(e.target.value)}
              spellCheck={false}
              aria-label="Matrix power exponent"
            />
          </Field>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("A^n", (A) => {
                const exponent = Number(power.trim());
                if (!Number.isInteger(exponent)) {
                  throw new Error("Enter an integer exponent; negative exponents invert A first.");
                }
                const result = matrixPower(A, exponent);
                if (!result) throw new Error("A is singular, so a negative power does not exist.");
                return {
                  title: `A^${exponent}`,
                  body: formatMatrix(result),
                  note: "Exponentiation by squaring; n = 0 returns the identity."
                };
              })
            }
          >
            A^n
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("LU", (A) => {
                const result = luDecompose(A);
                return {
                  title: "LU decomposition",
                  body: `L =\n${formatMatrix(result.L)}\n\nU =\n${formatMatrix(result.U)}\n\nP =\n${formatMatrix(result.P)}`,
                  note: result.singular
                    ? "A is singular: U has a zero pivot, so the factorisation is not unique."
                    : `P·A = L·U with partial pivoting; row order ${result.permutation
                        .map((row) => row + 1)
                        .join(" ")}.`
                };
              })
            }
          >
            LU
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("QR", (A) => {
                const result = qrDecompose(A);
                return {
                  title: "QR decomposition",
                  body: `Q =\n${formatMatrix(result.Q)}\n\nR =\n${formatMatrix(result.R)}`,
                  note: "Modified Gram–Schmidt: Q has orthonormal columns, R is upper triangular."
                };
              })
            }
          >
            QR
          </button>
          <button
            className="btn btn-sm"
            onClick={() =>
              compute("eigen (QR)", (A) => {
                const result = qrEigen(A);
                const lines = result.values.map((lambda, index) =>
                  lambda.im === 0
                    ? `λ${index + 1} = ${Number(lambda.re.toPrecision(10))}`
                    : `λ${index + 1} = ${formatComplexRow([lambda]).trim()}`
                );
                return {
                  title: "eigen (QR)",
                  body: lines.join("\n"),
                  note: result.note
                };
              })
            }
          >
            eigen (QR)
          </button>
        </div>
      </Card>

      <Card title={output ? output.title : "Output"}>
        {output ? (
          <>
            <div className="matrix-out">{output.body}</div>
            {output.note ? (
              <div style={{ marginTop: 10 }}>
                <Note>{output.note}</Note>
              </div>
            ) : null}
          </>
        ) : (
          <p className="small muted" style={{ margin: 0 }}>
            Pick an operation. Determinants, inverses, ranks and eigenvalues use LU, Gauss–Jordan,
            row-echelon and Durand–Kerner routines respectively.
          </p>
        )}
      </Card>
    </div>
  );
}
