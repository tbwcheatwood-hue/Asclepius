// Compute bridge: heavy numerical work leaves the UI thread. In the packaged
// Tauri app it runs in Rust on a blocking thread; in the browser (or whenever
// the IPC layer is unavailable) it runs in a module Web Worker.
//
// Every request gets a monotonically increasing id. Starting a new request on a
// channel (the task kind) rejects the older in-flight request with
// ComputeStaleError, so a stale mesh can never overwrite a newer frame.

export type ComputeAngleMode = "rad" | "deg" | "grad";

export interface IntegrateTask {
  kind: "integrate";
  expression: string;
  a: number;
  b: number;
  angleMode?: ComputeAngleMode;
}

export interface MatrixPowerTask {
  kind: "matrixPower";
  matrix: number[][];
  exponent: number;
}

export interface Mesh3DTask {
  kind: "mesh3d";
  expression: string;
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
  resolution: number;
  angleMode?: ComputeAngleMode;
}

export type ComputeTask = IntegrateTask | MatrixPowerTask | Mesh3DTask;

type TaskKind = ComputeTask["kind"];

export type ComputeValue = number | number[][];

export interface ComputeOptions {
  signal?: AbortSignal;
  /** Called with the id of a request that a newer request superseded. */
  onStale?: (id: number) => void;
}

export interface ComputeRequest<T> {
  id: number;
  promise: Promise<T>;
  cancel: () => void;
}

/** A newer request on the same channel replaced this one. */
export class ComputeStaleError extends Error {
  readonly id: number;

  constructor(id: number) {
    super(`Compute request ${id} was superseded by a newer request.`);
    this.name = "ComputeStaleError";
    this.id = id;
  }
}

export class ComputeCancelledError extends Error {
  readonly id: number;

  constructor(id: number) {
    super(`Compute request ${id} was cancelled.`);
    this.name = "ComputeCancelledError";
    this.id = id;
  }
}

export const isComputeStale = (error: unknown): error is ComputeStaleError =>
  error instanceof ComputeStaleError;

export const isComputeCancelled = (error: unknown): error is ComputeCancelledError =>
  error instanceof ComputeCancelledError;

interface WorkerReply {
  id: number;
  ok: boolean;
  result?: ComputeValue;
  error?: string;
}

interface PendingRequest {
  kind: TaskKind;
  resolve: (value: ComputeValue) => void;
  reject: (error: Error) => void;
  onStale?: (id: number) => void;
  detach?: () => void;
}

let nextRequestId = 1;
let worker: Worker | null = null;
const pending = new Map<number, PendingRequest>();

function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

function deferred<T>(): {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (error: Error) => void;
} {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function settle(id: number, value: ComputeValue): void {
  const entry = pending.get(id);
  if (!entry) return; // cancelled or already superseded
  pending.delete(id);
  entry.detach?.();
  entry.resolve(value);
}

function rejectRequest(id: number, error: Error): void {
  const entry = pending.get(id);
  if (!entry) return;
  pending.delete(id);
  entry.detach?.();
  entry.reject(error);
}

// ---------------------------------------------------------------------------
// Web Worker transport
// ---------------------------------------------------------------------------

function ensureWorker(): Worker {
  if (worker) return worker;
  const instance = new Worker(new URL("../workers/mathWorker.ts", import.meta.url), {
    type: "module",
    name: "calcmaster-math"
  });
  instance.onmessage = (event: MessageEvent<WorkerReply>) => {
    const reply = event.data;
    if (!reply || typeof reply.id !== "number") return;
    if (reply.ok) settle(reply.id, reply.result as ComputeValue);
    else rejectRequest(reply.id, new Error(reply.error || "The compute worker failed."));
  };
  instance.onerror = (event) => {
    const message = event.message || "The compute worker stopped unexpectedly.";
    failAll(new Error(message));
  };
  worker = instance;
  return instance;
}

function failAll(error: Error): void {
  for (const id of [...pending.keys()]) rejectRequest(id, error);
  worker?.terminate();
  worker = null;
}

function postToWorker(id: number, task: ComputeTask): void {
  ensureWorker().postMessage({ id, task });
}

// ---------------------------------------------------------------------------
// Tauri transport
// ---------------------------------------------------------------------------

async function runInTauri(task: ComputeTask): Promise<ComputeValue> {
  const { invoke } = await import("@tauri-apps/api/core");
  switch (task.kind) {
    case "integrate":
      return invoke<number>("compute_integrate", { request: task });
    case "matrixPower":
      return invoke<number[][]>("compute_matrix_power", { request: task });
    case "mesh3d":
      return invoke<number[][]>("compute_mesh3d", { request: task });
  }
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

export function runCompute(
  task: IntegrateTask,
  options?: ComputeOptions
): ComputeRequest<number>;
export function runCompute(
  task: MatrixPowerTask,
  options?: ComputeOptions
): ComputeRequest<number[][]>;
export function runCompute(
  task: Mesh3DTask,
  options?: ComputeOptions
): ComputeRequest<number[][]>;
export function runCompute<T>(task: ComputeTask, options: ComputeOptions = {}): ComputeRequest<T> {
  const id = nextRequestId++;
  const { promise, resolve, reject } = deferred<T>();

  // Supersede older work on the same channel before starting new work.
  for (const [olderId, entry] of pending) {
    if (entry.kind !== task.kind) continue;
    pending.delete(olderId);
    entry.detach?.();
    entry.onStale?.(olderId);
    entry.reject(new ComputeStaleError(olderId));
    if (worker) worker.postMessage({ type: "cancel", id: olderId });
  }

  const abortHandler = () => cancelCompute(id);
  const detachAbort = () => options.signal?.removeEventListener("abort", abortHandler);
  if (options.signal) {
    if (options.signal.aborted) {
      const cancelled = new ComputeCancelledError(id);
      reject(cancelled);
      return { id, promise, cancel: () => undefined };
    }
    options.signal.addEventListener("abort", abortHandler, { once: true });
  }

  pending.set(id, {
    kind: task.kind,
    resolve: (value) => resolve(value as T),
    reject,
    onStale: options.onStale,
    detach: detachAbort
  });

  const dispatch = async () => {
    if (isTauriRuntime()) {
      try {
        settle(id, await runInTauri(task));
        return;
      } catch {
        if (!pending.has(id)) return; // superseded or cancelled meanwhile
        // Plugin missing or IPC blocked in dev: fall back to the worker.
      }
    }
    try {
      postToWorker(id, task);
    } catch (error) {
      rejectRequest(id, error instanceof Error ? error : new Error(String(error)));
    }
  };

  void dispatch();

  return { id, promise, cancel: () => cancelCompute(id) };
}

export function cancelCompute(id: number): void {
  if (!pending.has(id)) return;
  rejectRequest(id, new ComputeCancelledError(id));
  if (pending.size === 0) {
    // Nothing is waiting on the worker any more: release it.
    worker?.terminate();
    worker = null;
    return;
  }
  worker?.postMessage({ type: "cancel", id });
}

/** Terminates the worker and rejects everything still in flight. */
export function disposeCompute(): void {
  for (const id of [...pending.keys()]) rejectRequest(id, new ComputeCancelledError(id));
  worker?.terminate();
  worker = null;
}

export function computeRuntime(): "tauri" | "worker" {
  return isTauriRuntime() ? "tauri" : "worker";
}
