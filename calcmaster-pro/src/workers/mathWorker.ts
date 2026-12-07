// Module Web Worker for the browser compute path. It mirrors the three Rust
// commands (integration, matrix power, surface mesh) using the same expression
// evaluator as the UI, and yields to the message queue so cancellation from a
// rapid slider drag is observed promptly.

import { compile } from "../lib/expr";
import type { AngleMode } from "../lib/expr";
import type { ComputeAngleMode, ComputeTask } from "../lib/computeBridge";

interface Incoming {
  id?: number;
  task?: ComputeTask;
  type?: "cancel";
}

interface Outgoing {
  id: number;
  ok: boolean;
  result?: number | number[][];
  error?: string;
}

interface WorkerScope {
  onmessage: ((event: MessageEvent<Incoming>) => void) | null;
  postMessage: (message: Outgoing) => void;
}

const scope = self as unknown as WorkerScope;

const MAX_EVALUATIONS = 200_000;
const MAX_RESOLUTION = 200;
const MAX_MATRIX_DIM = 16;
const MAX_EXPONENT = 32;

// The engine's AngleMode is widened to include "grad" in the same release;
// this keeps the worker compiled against either shape.
const toEngineMode = (mode: ComputeAngleMode | undefined): AngleMode =>
  (mode ?? "rad") as AngleMode;

class Cancelled extends Error {
  constructor() {
    super("The compute request was cancelled.");
    this.name = "Cancelled";
  }
}

const cancelled = new Set<number>();

function ensureActive(id: number): void {
  if (cancelled.has(id)) throw new Cancelled();
}

const yieldToQueue = (): Promise<void> =>
  new Promise((resolve) => {
    setTimeout(resolve, 0);
  });

interface Integrand {
  (x: number): number;
}

async function integrateTask(
  task: Extract<ComputeTask, { kind: "integrate" }>,
  id: number
): Promise<number> {
  const fn = compile(task.expression, toEngineMode(task.angleMode));
  let evaluations = 0;
  const sample: Integrand = (x) => {
    evaluations += 1;
    if (evaluations > MAX_EVALUATIONS) {
      throw new Error("The integral did not converge within the evaluation budget.");
    }
    const value = fn({ x });
    if (!Number.isFinite(value.re) || Math.abs(value.im) > 1e-9) {
      throw new Error(`The integrand is undefined at x = ${x}.`);
    }
    return value.re;
  };

  if (!Number.isFinite(task.a) || !Number.isFinite(task.b)) {
    throw new Error("Both integration bounds must be finite.");
  }
  if (task.a === task.b) return 0;
  const flipped = task.a > task.b;
  const lower = Math.min(task.a, task.b);
  const upper = Math.max(task.a, task.b);

  const compositeSimpson = async (n: number): Promise<number> => {
    const h = (upper - lower) / n;
    let sum = sample(lower) + sample(upper);
    for (let i = 1; i < n; i++) {
      sum += sample(lower + i * h) * (i % 2 === 0 ? 2 : 4);
      if (i % 4096 === 0) {
        await yieldToQueue();
        ensureActive(id);
      }
    }
    return (sum * h) / 3;
  };

  let panels = 64;
  let previous = await compositeSimpson(panels);
  for (;;) {
    await yieldToQueue();
    ensureActive(id);
    panels *= 2;
    const next = await compositeSimpson(panels);
    if (Math.abs(next - previous) <= 1e-10 * Math.max(1, Math.abs(next))) {
      return flipped ? -next : next;
    }
    if (panels >= 1 << 18 || evaluations >= MAX_EVALUATIONS) {
      throw new Error("The integral did not converge within the evaluation budget.");
    }
    previous = next;
  }
}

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

function matrixPowerTask(task: Extract<ComputeTask, { kind: "matrixPower" }>): number[][] {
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

async function meshTask(
  task: Extract<ComputeTask, { kind: "mesh3d" }>,
  id: number
): Promise<number[][]> {
  const resolution = Math.round(task.resolution);
  if (!Number.isFinite(task.xMin) || !Number.isFinite(task.xMax) || !Number.isFinite(task.yMin) || !Number.isFinite(task.yMax)) {
    throw new Error("The surface domain must use finite bounds.");
  }
  if (task.xMin >= task.xMax || task.yMin >= task.yMax) {
    throw new Error("Each axis needs a minimum below its maximum.");
  }
  if (resolution < 2 || resolution > MAX_RESOLUTION) {
    throw new Error(`Resolution must be between 2 and ${MAX_RESOLUTION}.`);
  }
  const fn = compile(task.expression, toEngineMode(task.angleMode));
  const rows: number[][] = [];
  for (let rowIndex = 0; rowIndex <= resolution; rowIndex++) {
    const y = task.yMin + ((task.yMax - task.yMin) * rowIndex) / resolution;
    const row: number[] = [];
    for (let columnIndex = 0; columnIndex <= resolution; columnIndex++) {
      const x = task.xMin + ((task.xMax - task.xMin) * columnIndex) / resolution;
      let value = NaN;
      try {
        const z = fn({ x, y });
        if (Number.isFinite(z.re) && Math.abs(z.im) < 1e-9) value = z.re;
      } catch {
        value = NaN;
      }
      row.push(value);
    }
    rows.push(row);
    if (rowIndex % 8 === 0) {
      await yieldToQueue();
      ensureActive(id);
    }
  }
  return rows;
}

async function handle(id: number, task: ComputeTask): Promise<void> {
  try {
    let result: number | number[][];
    switch (task.kind) {
      case "integrate":
        result = await integrateTask(task, id);
        break;
      case "matrixPower":
        result = matrixPowerTask(task);
        break;
      case "mesh3d":
        result = await meshTask(task, id);
        break;
    }
    if (cancelled.has(id)) return;
    scope.postMessage({ id, ok: true, result });
  } catch (error) {
    if (error instanceof Cancelled || cancelled.has(id)) return;
    scope.postMessage({
      id,
      ok: false,
      error: error instanceof Error ? error.message : "The compute worker failed."
    });
  } finally {
    cancelled.delete(id);
  }
}

scope.onmessage = (event: MessageEvent<Incoming>) => {
  const message = event.data;
  if (!message) return;
  if (message.type === "cancel") {
    if (typeof message.id === "number") {
      cancelled.add(message.id);
    }
    return;
  }
  if (typeof message.id !== "number" || !message.task) return;
  void handle(message.id, message.task);
};
