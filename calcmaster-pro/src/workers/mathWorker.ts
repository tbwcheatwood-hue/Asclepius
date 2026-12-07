// Module Web Worker for the browser compute path. It mirrors the Rust
// `compute_matrix_power` command: a short, self-contained matrix routine with
// the same validation and limits, so both runtimes answer identically.

import type { ComputeTask } from "../lib/computeBridge";

interface Incoming {
  id?: number;
  task?: ComputeTask;
}

interface Outgoing {
  id: number;
  ok: boolean;
  result?: number[][];
  error?: string;
}

interface WorkerScope {
  onmessage: ((event: MessageEvent<Incoming>) => void) | null;
  postMessage: (message: Outgoing) => void;
}

const scope = self as unknown as WorkerScope;

const MAX_MATRIX_DIM = 16;
const MAX_EXPONENT = 32;

function multiply(left: number[][], right: number[][]): number[][] {
  const n = left.length;
  const out: number[][] = Array.from({ length: n }, () => Array.from({ length: n }, () => 0));
  for (let row = 0; row < n; row++) {
    for (let column = 0; column < n; column++) {
      let total = 0;
      for (let inner = 0; inner < n; inner++) total += left[row][inner] * right[inner][column];
      out[row][column] = total;
    }
  }
  return out;
}

function matrixPowerTask(task: ComputeTask): number[][] {
  const n = task.matrix.length;
  if (n === 0 || n > MAX_MATRIX_DIM) {
    throw new Error(`Matrix power supports 1×1 through ${MAX_MATRIX_DIM}×${MAX_MATRIX_DIM} matrices.`);
  }
  if (task.matrix.some((row) => row.length !== n)) {
    throw new Error("Matrix power needs a square matrix.");
  }
  if (task.matrix.some((row) => row.some((value) => !Number.isFinite(value)))) {
    throw new Error("Matrix entries must be finite numbers.");
  }
  if (!Number.isInteger(task.exponent) || task.exponent < 0 || task.exponent > MAX_EXPONENT) {
    throw new Error(`Exponent must be an integer from 0 to ${MAX_EXPONENT}.`);
  }

  let result: number[][] = Array.from({ length: n }, (_, i) =>
    Array.from({ length: n }, (_, j) => (i === j ? 1 : 0))
  );
  let base = task.matrix.map((row) => row.slice());
  let exponent = task.exponent;
  while (exponent > 0) {
    if (exponent % 2 === 1) result = multiply(result, base);
    exponent = Math.floor(exponent / 2);
    if (exponent > 0) base = multiply(base, base);
  }
  if (result.some((row) => row.some((value) => !Number.isFinite(value)))) {
    throw new Error("The result exceeds the double-precision range.");
  }
  return result;
}

scope.onmessage = (event: MessageEvent<Incoming>) => {
  const message = event.data;
  if (!message || typeof message.id !== "number" || !message.task) return;
  try {
    const result = matrixPowerTask(message.task);
    scope.postMessage({ id: message.id, ok: true, result });
  } catch (error) {
    scope.postMessage({
      id: message.id,
      ok: false,
      error: error instanceof Error ? error.message : "The compute worker failed."
    });
  }
};
