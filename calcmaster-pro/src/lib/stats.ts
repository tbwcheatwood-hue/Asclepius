// Descriptive statistics, hypothesis testing and common distributions.

import { normalCdf, normalPdf, tTwoTailedP } from "./special";

export interface Descriptive {
  n: number;
  sum: number;
  mean: number;
  median: number;
  modes: number[];
  min: number;
  max: number;
  range: number;
  varianceSample: number;
  sdSample: number;
  variancePopulation: number;
  sdPopulation: number;
  q1: number;
  q3: number;
  iqr: number;
  skewness: number;
  cv: number;
}

export function parseDataset(text: string): number[] {
  return text
    .split(/[\s,;]+/)
    .map((t) => t.trim())
    .filter((t) => t.length > 0)
    .map(Number)
    .filter((n) => Number.isFinite(n));
}

function median(sorted: number[]): number {
  const n = sorted.length;
  if (n === 0) return NaN;
  const mid = Math.floor(n / 2);
  return n % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function quantile(sorted: number[], p: number): number {
  if (sorted.length === 0) return NaN;
  const pos = (sorted.length - 1) * p;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  if (lo === hi) return sorted[lo];
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

export function describe(data: number[]): Descriptive | null {
  if (data.length === 0) return null;
  const sorted = [...data].sort((a, b) => a - b);
  const n = data.length;
  const sum = data.reduce((a, b) => a + b, 0);
  const mean = sum / n;
  const variancePopulation =
    n === 0 ? NaN : data.reduce((acc, v) => acc + (v - mean) ** 2, 0) / n;
  const varianceSample = n > 1 ? (variancePopulation * n) / (n - 1) : NaN;
  const sdSample = Math.sqrt(varianceSample);
  const sdPopulation = Math.sqrt(variancePopulation);

  const counts = new Map<number, number>();
  for (const v of data) counts.set(v, (counts.get(v) ?? 0) + 1);
  const maxCount = Math.max(...counts.values());
  const modes = maxCount > 1 ? [...counts.entries()].filter(([, c]) => c === maxCount).map(([v]) => v) : [];

  const skewness =
    n > 2 && sdSample > 0
      ? (n / ((n - 1) * (n - 2))) *
        data.reduce((acc, v) => acc + ((v - mean) / sdSample) ** 3, 0)
      : NaN;

  const q1 = quantile(sorted, 0.25);
  const q3 = quantile(sorted, 0.75);

  return {
    n,
    sum,
    mean,
    median: median(sorted),
    modes: modes.sort((a, b) => a - b),
    min: sorted[0],
    max: sorted[n - 1],
    range: sorted[n - 1] - sorted[0],
    varianceSample,
    sdSample,
    variancePopulation,
    sdPopulation,
    q1,
    q3,
    iqr: q3 - q1,
    skewness,
    cv: mean === 0 ? NaN : sdSample / Math.abs(mean)
  };
}

export interface TTest {
  t: number;
  df: number;
  p: number;
  mean: number;
  sd: number;
  standardError: number;
  effect: number;
}

/** Two-tailed one-sample t-test of the mean against μ₀. */
export function oneSampleT(data: number[], mu0: number): TTest | null {
  if (data.length < 2) return null;
  const stats = describe(data);
  if (!stats) return null;
  const se = stats.sdSample / Math.sqrt(stats.n);
  if (!Number.isFinite(se) || se === 0) return null;
  const t = (stats.mean - mu0) / se;
  const df = stats.n - 1;
  return {
    t,
    df,
    p: tTwoTailedP(t, df),
    mean: stats.mean,
    sd: stats.sdSample,
    standardError: se,
    effect: (stats.mean - mu0) / stats.sdSample
  };
}

export interface NormalSummary {
  z: number;
  pdf: number;
  below: number;
  above: number;
}

export function normalSummary(x: number, mean: number, sd: number): NormalSummary | null {
  if (sd <= 0) return null;
  const z = (x - mean) / sd;
  const below = normalCdf(z);
  return { z, pdf: normalPdf(z) / sd, below, above: 1 - below };
}

export interface BinomialSummary {
  pmf: number;
  cdfAtMost: number;
  cdfAtLeast: number;
  mean: number;
  sd: number;
}

export function binomialSummary(n: number, p: number, k: number): BinomialSummary | null {
  if (n < 0 || p < 0 || p > 1 || !Number.isInteger(n)) return null;
  const pmf = binomPmf(n, p, k);
  let cdf = 0;
  for (let i = 0; i <= Math.floor(k); i++) cdf += binomPmf(n, p, i);
  return {
    pmf,
    cdfAtMost: cdf,
    cdfAtLeast: 1 - cdf + pmf,
    mean: n * p,
    sd: Math.sqrt(n * p * (1 - p))
  };
}

function binomPmf(n: number, p: number, k: number): number {
  if (k < 0 || k > n || !Number.isInteger(k)) return 0;
  // p = 0 and p = 1 are valid inputs but make k·ln(p) or (n−k)·ln(1−p) a
  // 0·(−∞) NaN, so the whole probability came back NaN.
  if (p === 0) return k === 0 ? 1 : 0;
  if (p === 1) return k === n ? 1 : 0;
  let logCoeff = 0;
  for (let i = 1; i <= k; i++) logCoeff += Math.log(n - k + i) - Math.log(i);
  return Math.exp(logCoeff + k * Math.log(p) + (n - k) * Math.log(1 - p));
}

export function poissonPmf(lambda: number, k: number): number {
  // λ = 0 is the degenerate distribution at 0, where P(0) = 1.
  if (lambda === 0) return k === 0 ? 1 : 0;
  if (lambda < 0 || k < 0 || !Number.isInteger(k)) return 0;
  let logFact = 0;
  for (let i = 2; i <= k; i++) logFact += Math.log(i);
  return Math.exp(-lambda + k * Math.log(lambda) - logFact);
}

export interface HistogramBin {
  from: number;
  to: number;
  count: number;
}

export function histogram(data: number[], bins = 10): HistogramBin[] {
  if (data.length === 0) return [];
  const min = Math.min(...data);
  const max = Math.max(...data);
  const count = Math.min(Math.max(1, bins), 24);
  const width = (max - min) / count || 1;
  const out: HistogramBin[] = Array.from({ length: count }, (_, i) => ({
    from: min + i * width,
    to: min + (i + 1) * width,
    count: 0
  }));
  for (const v of data) {
    const idx = Math.min(count - 1, Math.max(0, Math.floor((v - min) / width)));
    out[idx].count++;
  }
  return out;
}
