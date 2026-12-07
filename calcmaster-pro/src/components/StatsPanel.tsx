// Statistics workspace.

import { useMemo, useState } from "react";
import type { DisplayOptions } from "../lib/format";
import { formatNumber } from "../lib/format";
import {
  binomialSummary,
  describe,
  histogram,
  normalSummary,
  oneSampleT,
  parseDataset
} from "../lib/stats";
import { Card, Field, Note, Table } from "./ui";

export function StatsPanel({ display }: { display: DisplayOptions }) {
  const [text, setText] = useState("12, 15, 11, 18, 22, 14, 16, 19, 13, 17");
  const [mu0, setMu0] = useState(14);
  const [normalX, setNormalX] = useState(1.96);
  const [normalMean, setNormalMean] = useState(0);
  const [normalSd, setNormalSd] = useState(1);
  const [binomN, setBinomN] = useState(10);
  const [binomP, setBinomP] = useState(0.5);
  const [binomK, setBinomK] = useState(3);

  const data = useMemo(() => parseDataset(text), [text]);
  const stats = useMemo(() => describe(data), [data]);
  const bins = useMemo(() => histogram(data, 10), [data]);
  const tTest = useMemo(() => oneSampleT(data, mu0), [data, mu0]);
  const normal = useMemo(
    () => normalSummary(normalX, normalMean, normalSd),
    [normalX, normalMean, normalSd]
  );
  const binom = useMemo(
    () => binomialSummary(Math.round(binomN), binomP, binomK),
    [binomN, binomP, binomK]
  );

  const fmt = (v: number) => formatNumber(v, display);
  const maxCount = Math.max(1, ...bins.map((bin) => bin.count));

  return (
    <div className="panel">
      <div className="columns wide-left">
        <Card title="Dataset" hint={`${data.length} values`}>
          <textarea
            className="textarea"
            value={text}
            onChange={(e) => setText(e.target.value)}
            spellCheck={false}
          />
          <p className="small muted" style={{ marginTop: 8, marginBottom: 0 }}>
            Separate values with commas, spaces or newlines. Non-numeric tokens are ignored.
          </p>
          <div className="histogram" style={{ marginTop: 12 }}>
            {bins.map((bin, index) => (
              <div
                key={index}
                className="hist-bar"
                style={{ height: `${Math.max(3, (bin.count / maxCount) * 100)}%` }}
                title={`${fmt(bin.from)} – ${fmt(bin.to)}: ${bin.count}`}
              />
            ))}
          </div>
          <div className="hist-labels">
            <span>{stats ? fmt(stats.min) : "—"}</span>
            <span>histogram · 10 bins</span>
            <span>{stats ? fmt(stats.max) : "—"}</span>
          </div>
        </Card>

        <Card title="Descriptive statistics">
          {stats ? (
            <Table
              head={["Measure", "Value"]}
              rows={[
                ["n", stats.n],
                ["sum", fmt(stats.sum)],
                ["mean", fmt(stats.mean)],
                ["median", fmt(stats.median)],
                ["mode", stats.modes.length ? stats.modes.map(fmt).join(", ") : "no repeated value"],
                ["min / max", `${fmt(stats.min)} / ${fmt(stats.max)}`],
                ["range", fmt(stats.range)],
                ["Q1 / Q3", `${fmt(stats.q1)} / ${fmt(stats.q3)}`],
                ["IQR", fmt(stats.iqr)],
                ["variance (sample)", fmt(stats.varianceSample)],
                ["std dev (sample)", fmt(stats.sdSample)],
                ["variance (population)", fmt(stats.variancePopulation)],
                ["std dev (population)", fmt(stats.sdPopulation)],
                ["skewness", fmt(stats.skewness)],
                ["CV", Number.isFinite(stats.cv) ? `${(stats.cv * 100).toFixed(2)}%` : "n/a"]
              ]}
            />
          ) : (
            <p className="small muted" style={{ margin: 0 }}>
              Enter at least one number.
            </p>
          )}
        </Card>
      </div>

      <div className="columns">
        <Card title="One-sample t-test" hint="two-tailed">
          <div className="grid-fields">
            <Field label="Hypothesised μ₀">
              <input className="input" value={mu0} onChange={(e) => setMu0(Number(e.target.value))} />
            </Field>
          </div>
          {tTest ? (
            <>
              <Table
                head={["Statistic", "Value"]}
                rows={[
                  ["t", fmt(tTest.t)],
                  ["df", tTest.df],
                  ["p (two-tailed)", fmt(tTest.p)],
                  ["standard error", fmt(tTest.standardError)],
                  ["Cohen's d", fmt(tTest.effect)]
                ]}
              />
              <Note tone={tTest.p < 0.05 ? "warn" : "info"}>
                {tTest.p < 0.05
                  ? `p = ${fmt(tTest.p)} < 0.05: the sample mean differs significantly from μ₀ at the 5% level.`
                  : `p = ${fmt(tTest.p)} ≥ 0.05: not enough evidence to reject μ₀ at the 5% level.`}
              </Note>
            </>
          ) : (
            <p className="small muted">
              A t-test needs at least two values and a non-zero standard deviation.
            </p>
          )}
        </Card>

        <Card title="Normal distribution">
          <div className="grid-fields">
            <Field label="x">
              <input className="input" value={normalX} onChange={(e) => setNormalX(Number(e.target.value))} />
            </Field>
            <Field label="mean μ">
              <input className="input" value={normalMean} onChange={(e) => setNormalMean(Number(e.target.value))} />
            </Field>
            <Field label="std dev σ">
              <input className="input" value={normalSd} onChange={(e) => setNormalSd(Number(e.target.value))} />
            </Field>
          </div>
          {normal ? (
            <Table
              head={["Quantity", "Value"]}
              rows={[
                ["z-score", fmt(normal.z)],
                ["density f(x)", fmt(normal.pdf)],
                ["P(X ≤ x)", fmt(normal.below)],
                ["P(X > x)", fmt(normal.above)]
              ]}
            />
          ) : (
            <Note tone="warn">σ must be greater than zero.</Note>
          )}
        </Card>

        <Card title="Binomial distribution">
          <div className="grid-fields">
            <Field label="trials n">
              <input className="input" value={binomN} onChange={(e) => setBinomN(Number(e.target.value))} />
            </Field>
            <Field label="probability p">
              <input className="input" value={binomP} onChange={(e) => setBinomP(Number(e.target.value))} />
            </Field>
            <Field label="successes k">
              <input className="input" value={binomK} onChange={(e) => setBinomK(Number(e.target.value))} />
            </Field>
          </div>
          {binom ? (
            <Table
              head={["Quantity", "Value"]}
              rows={[
                ["P(X = k)", fmt(binom.pmf)],
                ["P(X ≤ k)", fmt(binom.cdfAtMost)],
                ["P(X ≥ k)", fmt(binom.cdfAtLeast)],
                ["mean np", fmt(binom.mean)],
                ["std dev √(npq)", fmt(binom.sd)]
              ]}
            />
          ) : (
            <Note tone="warn">n must be a non-negative integer and 0 ≤ p ≤ 1.</Note>
          )}
        </Card>
      </div>
    </div>
  );
}
