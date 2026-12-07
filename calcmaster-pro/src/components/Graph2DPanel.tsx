// 2D graphing workspace: layers, viewport interaction, intersections, export.

import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import type { AngleMode } from "../lib/expr";
import type { DisplayOptions } from "../lib/format";
import {
  LAYER_COLORS,
  LayerKind,
  ParamValues,
  ParameterSpec,
  Poi,
  Scene,
  Viewport,
  buildScene,
  detectParameters,
  drawScene,
  exportSceneCsv,
  exportScenePdf,
  exportScenePng,
  exportSceneSvg,
  findIntersections,
  findPointsOfInterest,
  kindLabel,
  nearestPoi,
  parseScatter
} from "../lib/graph2d";
import type { GraphLayer } from "../lib/graph2d";
import { loadGraph2D, saveGraph2D, type StoredGraphOptions } from "../lib/panelState";
import { Card, Field, Note } from "./ui";

const TWO_PI = Math.PI * 2;

const newId = () => `layer-${Math.random().toString(36).slice(2, 9)}`;

function makeLayer(kind: LayerKind, colorIndex: number): GraphLayer {
  const color = LAYER_COLORS[colorIndex % LAYER_COLORS.length];
  const base: GraphLayer = {
    id: newId(),
    kind,
    color,
    visible: true,
    f: "",
    g: "",
    data: "",
    t0: 0,
    t1: TWO_PI,
    derive: "none"
  };
  switch (kind) {
    case "function":
      return { ...base, f: "sin(x)" };
    case "parametric":
      return { ...base, f: "cos(3*t)", g: "sin(2*t)" };
    case "polar":
      return { ...base, f: "1 + cos(theta)" };
    case "implicit":
      return { ...base, f: "x^2 + y^2 = 9", g: "0" };
    case "inequality":
      return { ...base, f: "y <= 0.5*x^2 - 2" };
    case "slope":
      return { ...base, f: "0.4*y - 0.1*x", solutions: [{ x0: 0, y0: 1 }] };
    case "points":
      return { ...base, f: "measurements", data: "0, 1\n1, 3\n2, 2.4\n3, 5.1\n4, 4.6\n5, 7.2" };
    default:
      return base;
  }
}

const LAYER_KINDS: LayerKind[] = [
  "function",
  "parametric",
  "polar",
  "implicit",
  "inequality",
  "slope",
  "points"
];

const DEFAULT_VIEW: Viewport = { xMin: -10, xMax: 10, yMin: -6, yMax: 6 };

// Zooming far enough in drives the span to 0 (and 1/span to Infinity); zooming
// out past these bounds makes tick generation meaningless. Reject both.
const MIN_SPAN = 1e-9;
const MAX_SPAN = 1e12;

function clampView(view: Viewport): Viewport | null {
  const spanX = view.xMax - view.xMin;
  const spanY = view.yMax - view.yMin;
  if (!Number.isFinite(spanX) || !Number.isFinite(spanY)) return null;
  if (spanX < MIN_SPAN || spanY < MIN_SPAN) return null;
  if (spanX > MAX_SPAN || spanY > MAX_SPAN) return null;
  return view;
}

export function Graph2DPanel({
  angleMode,
  display
}: {
  angleMode: AngleMode;
  display: DisplayOptions;
}) {
  // Layers, viewport and grid options survive tab switches and workspace imports.
  const stored = useMemo(loadGraph2D, []);
  const [layers, setLayers] = useState<GraphLayer[]>(() =>
    stored && stored.layers.length > 0
      ? (stored.layers as GraphLayer[])
      : [makeLayer("function", 0), { ...makeLayer("function", 1), f: "x^2 / 8 - 2" }]
  );
  const [view, setView] = useState<Viewport>(stored?.view ?? DEFAULT_VIEW);
  const [options, setOptions] = useState<StoredGraphOptions>(
    stored?.options ?? {
      grid: true,
      labels: true,
      minorGrid: true,
      gridStyle: "lines"
    }
  );

  useEffect(() => {
    saveGraph2D({ layers, view, options });
  }, [layers, view, options]);
  const [size, setSize] = useState({ width: 800, height: 460 });
  const [readout, setReadout] = useState<{ x: number; y: number } | null>(null);
  const [animate, setAnimate] = useState(false);
  const [phase, setPhase] = useState(1);
  const [status, setStatus] = useState("");
  const [showIntersections, setShowIntersections] = useState(true);
  const [panning, setPanning] = useState(false);
  const [showPois, setShowPois] = useState(true);
  const [paramOverrides, setParamOverrides] = useState<Record<string, Partial<ParameterSpec>>>({});
  const [animateParams, setAnimateParams] = useState(false);
  const [selectedPoi, setSelectedPoi] = useState<Poi | null>(null);
  // The rendered scene lives in state (not only a ref) so the legend, notices
  // and readout describe the frame on screen instead of the previous one.
  const [scene, setScene] = useState<Scene | null>(null);

  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const sceneRef = useRef<Scene | null>(null);
  const dragRef = useRef<{ x: number; y: number; view: Viewport } | null>(null);
  const pendingViewRef = useRef<Viewport | null>(null);
  const panFrameRef = useRef<number | null>(null);
  const clickRef = useRef<{ px: number; py: number } | null>(null);

  // Intersection hunting evaluates every pair of curves at 1600 samples. Defer
  // it so a drag or a wheel zoom redraws the curves immediately and the crosses
  // catch up a frame later, instead of every pointer event blocking the frame.
  const deferredView = useDeferredValue(view);

  // Auto-detected parameters become sliders; the overrides hold user edits and
  // the animation loop's current values.
  const detectedParams = useMemo(() => detectParameters(layers), [layers]);
  const params = useMemo<ParamValues>(() => {
    const values: ParamValues = {};
    for (const spec of detectedParams) {
      values[spec.name] = paramOverrides[spec.name]?.value ?? spec.value;
    }
    return values;
  }, [detectedParams, paramOverrides]);

  const intersections = useMemo(
    () => (showIntersections ? findIntersections(layers, deferredView, angleMode, params) : []),
    [layers, deferredView, angleMode, showIntersections, params]
  );

  const pois = useMemo(
    () => (showPois ? findPointsOfInterest(layers, deferredView, angleMode, params) : []),
    [layers, deferredView, angleMode, showPois, params]
  );

  // Canvas sizing follows the panel, so the graph is crisp at any window size.
  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const observer = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (rect && rect.width > 0 && rect.height > 0) {
        setSize({ width: Math.round(rect.width), height: Math.round(rect.height) });
      }
    });
    observer.observe(wrap);
    return () => observer.disconnect();
  }, []);

  useEffect(
    () => () => {
      if (panFrameRef.current !== null) cancelAnimationFrame(panFrameRef.current);
    },
    []
  );

  // Parameter animation: each slider oscillates inside its own range. The loop
  // is cancelled on stop and on unmount.
  useEffect(() => {
    if (!animateParams || detectedParams.length === 0) return;
    let frame = 0;
    const start = performance.now();
    const loop = (now: number) => {
      const seconds = (now - start) / 1000;
      setParamOverrides((current) => {
        const next = { ...current };
        detectedParams.forEach((spec, index) => {
          const min = current[spec.name]?.min ?? spec.min;
          const max = current[spec.name]?.max ?? spec.max;
          const phase = seconds * 0.9 + index * 1.1;
          next[spec.name] = {
            ...current[spec.name],
            value: min + (max - min) * (0.5 + 0.5 * Math.sin(phase))
          };
        });
        return next;
      });
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(frame);
  }, [animateParams, detectedParams]);

  // Animation drives parametric/polar curves over their parameter range.
  useEffect(() => {
    if (!animate) {
      setPhase(1);
      return;
    }
    let frame = 0;
    const start = performance.now();
    const loop = (now: number) => {
      const p = ((now - start) % 4200) / 4200;
      setPhase(0.03 + p * 0.97);
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(frame);
  }, [animate]);

  // Draw
  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(size.width * dpr);
    canvas.height = Math.round(size.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const built = buildScene(view, size, layers, options, angleMode, phase, intersections, {
      params,
      pois
    });
    sceneRef.current = built;
    setScene(built);
    drawScene(ctx, built);
  }, [view, size, layers, options, angleMode, phase, intersections, params, pois]);

  // Wheel zoom needs a non-passive listener to prevent page scrolling.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const fx = (event.clientX - rect.left) / rect.width;
      const fy = 1 - (event.clientY - rect.top) / rect.height;
      const factor = Math.exp(event.deltaY * 0.0012);
      setView((current) => {
        const xAnchor = current.xMin + fx * (current.xMax - current.xMin);
        const yAnchor = current.yMin + fy * (current.yMax - current.yMin);
        const next = {
          xMin: xAnchor - (xAnchor - current.xMin) * factor,
          xMax: xAnchor + (current.xMax - xAnchor) * factor,
          yMin: yAnchor - (yAnchor - current.yMin) * factor,
          yMax: yAnchor + (current.yMax - yAnchor) * factor
        };
        return clampView(next) ?? current;
      });
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, []);

  const updateLayer = (id: string, patch: Partial<GraphLayer>) => {
    setLayers((current) => current.map((l) => (l.id === id ? { ...l, ...patch } : l)));
  };

  const changeKind = (id: string, kind: LayerKind) => {
    setLayers((current) =>
      current.map((layer, index) =>
        layer.id === id
          ? { ...makeLayer(kind, index), id: layer.id, color: layer.color, visible: layer.visible }
          : layer
      )
    );
  };

  const updateParam = (name: string, patch: Partial<ParameterSpec>) => {
    const spec = detectedParams.find((p) => p.name === name);
    if (!spec) return;
    setParamOverrides((current) => ({
      ...current,
      [name]: { ...spec, ...current[name], ...patch }
    }));
  };

  const addLayer = (kind: LayerKind) => {
    setLayers((current) => [...current, makeLayer(kind, current.length)]);
  };

  const zoom = (factor: number) => {
    setView((current) => {
      const cx = (current.xMin + current.xMax) / 2;
      const cy = (current.yMin + current.yMax) / 2;
      const halfX = ((current.xMax - current.xMin) / 2) * factor;
      const halfY = ((current.yMax - current.yMin) / 2) * factor;
      const next = { xMin: cx - halfX, xMax: cx + halfX, yMin: cy - halfY, yMax: cy + halfY };
      return clampView(next) ?? current;
    });
  };

  const updateViewField = (key: keyof Viewport, raw: string) => {
    const value = Number(raw);
    if (!Number.isFinite(value)) return;
    setView((current) => clampView({ ...current, [key]: value }) ?? current);
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    try {
      (event.target as HTMLCanvasElement).setPointerCapture(event.pointerId);
    } catch {
      // Pointer capture is optional: dragging still works without it.
    }
    dragRef.current = { x: event.clientX, y: event.clientY, view };
    clickRef.current = { px: event.clientX, py: event.clientY };
    setPanning(true);
  };

  const worldAt = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return {
      x: view.xMin + ((event.clientX - rect.left) / rect.width) * (view.xMax - view.xMin),
      y: view.yMax - ((event.clientY - rect.top) / rect.height) * (view.yMax - view.yMin)
    };
  };

  // 14 screen pixels expressed in world units, for snapping to POI markers.
  const poiTolerance = ((view.xMax - view.xMin) / Math.max(1, size.width)) * 14;

  const onPointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    const world = {
      x: view.xMin + (px / rect.width) * (view.xMax - view.xMin),
      y: view.yMax - (py / rect.height) * (view.yMax - view.yMin)
    };
    const snap = nearestPoi(pois, world.x, world.y, poiTolerance);
    setReadout(snap ? { x: snap.poi.x, y: snap.poi.y } : world);
    if (snap) setSelectedPoi(snap.poi);

    const drag = dragRef.current;
    if (!drag) return;
    const dx = ((event.clientX - drag.x) / rect.width) * (drag.view.xMax - drag.view.xMin);
    const dy = ((event.clientY - drag.y) / rect.height) * (drag.view.yMax - drag.view.yMin);
    // Coalesce to one state update per animation frame: pointermove fires far
    // more often than the screen refreshes, and each update resamples every
    // layer.
    pendingViewRef.current = {
      xMin: drag.view.xMin - dx,
      xMax: drag.view.xMax - dx,
      yMin: drag.view.yMin + dy,
      yMax: drag.view.yMax + dy
    };
    if (panFrameRef.current === null) {
      panFrameRef.current = requestAnimationFrame(() => {
        panFrameRef.current = null;
        const pending = pendingViewRef.current;
        pendingViewRef.current = null;
        if (pending) setView((current) => clampView(pending) ?? current);
      });
    }
  };

  const endDrag = () => {
    dragRef.current = null;
    setPanning(false);
  };

  /** A short click adds an initial condition to the slope-field layer. */
  const onPointerUp = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const start = clickRef.current;
    clickRef.current = null;
    endDrag();
    if (!start) return;
    const moved = Math.hypot(event.clientX - start.px, event.clientY - start.py);
    if (moved > 4) return;

    const world = worldAt(event);
    const snap = nearestPoi(pois, world.x, world.y, poiTolerance);
    if (snap) {
      setSelectedPoi(snap.poi);
      setReadout({ x: snap.poi.x, y: snap.poi.y });
      return;
    }

    const slopeLayer = layers.find((layer) => layer.visible && layer.kind === "slope");
    if (!slopeLayer) return;
    const next = [...(slopeLayer.solutions ?? []), { x0: world.x, y0: world.y }].slice(-12);
    updateLayer(slopeLayer.id, { solutions: next });
    setStatus(
      `Initial condition (${world.x.toFixed(3)}, ${world.y.toFixed(3)}) integrated both ways.`
    );
  };

  const doExport = async (
    kind: "png" | "png-transparent" | "svg" | "pdf" | "csv"
  ) => {
    const scene = sceneRef.current;
    if (!scene) return;
    setStatus("Exporting…");
    try {
      const result =
        kind === "png"
          ? await exportScenePng(scene)
          : kind === "png-transparent"
            ? await exportScenePng(scene, "calcmaster-graph-transparent.png", {
                transparent: true
              })
            : kind === "svg"
              ? await exportSceneSvg(scene)
              : kind === "csv"
                ? await exportSceneCsv(layers, view, angleMode, params)
                : await exportScenePdf(scene);
      if (result === "cancelled") {
        setStatus("Export cancelled.");
      } else if (kind === "csv") {
        setStatus("Exported CSV samples.");
      } else {
        setStatus(`Exported ${kind.toUpperCase()} (high DPI).`);
      }
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "Export failed.");
    }
  };

  const errors = scene?.errors ?? {};
  const notices = scene?.notices ?? {};

  return (
    <div className="graph">
      <div className="graph-side">
        <Card title="Layers" hint={`${layers.length} layers`}>
          <div className="row" style={{ marginBottom: 10 }}>
            <button className="btn btn-sm" onClick={() => addLayer("function")}>
              + y=f(x)
            </button>
            <button className="btn btn-sm" onClick={() => addLayer("parametric")}>
              + param
            </button>
            <button className="btn btn-sm" onClick={() => addLayer("polar")}>
              + polar
            </button>
          </div>
          <div className="row" style={{ marginBottom: 10 }}>
            <button className="btn btn-sm" onClick={() => addLayer("implicit")}>
              + implicit
            </button>
            <button className="btn btn-sm" onClick={() => addLayer("points")}>
              + data
            </button>
          </div>
          <div className="row" style={{ marginBottom: 10 }}>
            <button className="btn btn-sm" onClick={() => addLayer("inequality")}>
              + region
            </button>
            <button className="btn btn-sm" onClick={() => addLayer("slope")}>
              + slope field
            </button>
          </div>

          <div className="stack">
            {layers.map((layer) => {
              const error = errors[layer.id];
              const points = layer.kind === "points" ? parseScatter(layer.data).length : 0;
              return (
                <div key={layer.id} className={`layer ${layer.visible ? "" : "is-hidden"}`}>
                  <div className="layer-head">
                    <input
                      type="color"
                      value={layer.color}
                      onChange={(e) => updateLayer(layer.id, { color: e.target.value })}
                      style={{
                        width: 22,
                        height: 22,
                        padding: 0,
                        border: "none",
                        background: "transparent",
                        cursor: "pointer"
                      }}
                      title="Layer colour"
                    />
                    <select
                      className="select layer-kind"
                      value={layer.kind}
                      onChange={(e) => changeKind(layer.id, e.target.value as LayerKind)}
                      style={{ padding: "2px 4px", fontSize: 11, maxWidth: 116 }}
                      title="Layer type"
                    >
                      {LAYER_KINDS.map((kind) => (
                        <option key={kind} value={kind}>
                          {kindLabel(kind)}
                        </option>
                      ))}
                    </select>
                    <button
                      className="icon-btn"
                      title={layer.visible ? "Hide layer" : "Show layer"}
                      onClick={() => updateLayer(layer.id, { visible: !layer.visible })}
                    >
                      {layer.visible ? "◉" : "○"}
                    </button>
                    <button
                      className="icon-btn"
                      title="Remove layer"
                      onClick={() => setLayers((current) => current.filter((l) => l.id !== layer.id))}
                    >
                      ✕
                    </button>
                  </div>

                  {layer.kind === "function" && (
                    <label className="layer-input">
                      <span className="layer-prefix">y =</span>
                      <input
                        className="input"
                        value={layer.f}
                        onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                        spellCheck={false}
                      />
                    </label>
                  )}

                  {layer.kind === "parametric" && (
                    <>
                      <label className="layer-input">
                        <span className="layer-prefix">x(t)=</span>
                        <input
                          className="input"
                          value={layer.f}
                          onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                          spellCheck={false}
                        />
                      </label>
                      <label className="layer-input">
                        <span className="layer-prefix">y(t)=</span>
                        <input
                          className="input"
                          value={layer.g}
                          onChange={(e) => updateLayer(layer.id, { g: e.target.value })}
                          spellCheck={false}
                        />
                      </label>
                      <div className="split">
                        <label className="layer-input">
                          <span className="layer-prefix">t₀</span>
                          <input
                            className="input"
                            value={layer.t0}
                            onChange={(e) => updateLayer(layer.id, { t0: Number(e.target.value) })}
                          />
                        </label>
                        <label className="layer-input">
                          <span className="layer-prefix">t₁</span>
                          <input
                            className="input"
                            value={layer.t1}
                            onChange={(e) => updateLayer(layer.id, { t1: Number(e.target.value) })}
                          />
                        </label>
                      </div>
                    </>
                  )}

                  {layer.kind === "polar" && (
                    <>
                      <label className="layer-input">
                        <span className="layer-prefix">r(θ)=</span>
                        <input
                          className="input"
                          value={layer.f}
                          onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                          spellCheck={false}
                        />
                      </label>
                      <div className="split">
                        <label className="layer-input">
                          <span className="layer-prefix">θ₀</span>
                          <input
                            className="input"
                            value={layer.t0}
                            onChange={(e) => updateLayer(layer.id, { t0: Number(e.target.value) })}
                          />
                        </label>
                        <label className="layer-input">
                          <span className="layer-prefix">θ₁</span>
                          <input
                            className="input"
                            value={layer.t1}
                            onChange={(e) => updateLayer(layer.id, { t1: Number(e.target.value) })}
                          />
                        </label>
                      </div>
                    </>
                  )}

                  {layer.kind === "inequality" && (
                    <label className="layer-input">
                      <span className="layer-prefix">region</span>
                      <input
                        className="input"
                        value={layer.f}
                        onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                        placeholder="y <= x^2"
                        spellCheck={false}
                      />
                    </label>
                  )}

                  {layer.kind === "slope" && (
                    <>
                      <label className="layer-input">
                        <span className="layer-prefix">y' =</span>
                        <input
                          className="input"
                          value={layer.f}
                          onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                          placeholder="x - y"
                          spellCheck={false}
                        />
                      </label>
                      {(layer.solutions ?? []).length > 0 && (
                        <div className="pill-row">
                          {(layer.solutions ?? []).map((solution, index) => (
                            <button
                              key={`${solution.x0}-${solution.y0}-${index}`}
                              className="chip"
                              title="Remove this initial condition"
                              onClick={() =>
                                updateLayer(layer.id, {
                                  solutions: (layer.solutions ?? []).filter((_, i) => i !== index)
                                })
                              }
                            >
                              ({solution.x0.toFixed(2)}, {solution.y0.toFixed(2)}) ✕
                            </button>
                          ))}
                        </div>
                      )}
                      <span className="small muted">Click the graph to add an initial condition.</span>
                    </>
                  )}

                  {layer.kind === "implicit" && (
                    <>
                      <label className="layer-input">
                        <span className="layer-prefix">F =</span>
                        <input
                          className="input"
                          value={layer.f}
                          onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                          spellCheck={false}
                        />
                      </label>
                      <label className="layer-input">
                        <span className="layer-prefix">c =</span>
                        <input
                          className="input"
                          value={layer.g}
                          onChange={(e) => updateLayer(layer.id, { g: e.target.value })}
                          spellCheck={false}
                        />
                      </label>
                      <span className="small muted">
                        Tip: type an equation such as x^2 + y^2 = 16 to ignore c.
                      </span>
                    </>
                  )}

                  {layer.kind === "points" && (
                    <>
                      <label className="layer-input">
                        <span className="layer-prefix">name</span>
                        <input
                          className="input"
                          value={layer.f}
                          onChange={(e) => updateLayer(layer.id, { f: e.target.value })}
                        />
                      </label>
                      <textarea
                        className="textarea"
                        style={{ minHeight: 66, fontSize: 11.5 }}
                        value={layer.data}
                        onChange={(e) => updateLayer(layer.id, { data: e.target.value })}
                        spellCheck={false}
                        placeholder="x, y per line"
                      />
                      <span className="small muted">{points} points parsed</span>
                    </>
                  )}

                  {layer.kind === "function" && (
                    <select
                      className="select"
                      value={layer.derive}
                      onChange={(e) =>
                        updateLayer(layer.id, { derive: e.target.value as GraphLayer["derive"] })
                      }
                      style={{ padding: "5px 8px", fontSize: 11.5 }}
                    >
                      <option value="none">plot f(x) only</option>
                      <option value="derivative">overlay d/dx f(x)</option>
                      <option value="integral">overlay ∫ f(x) dx</option>
                    </select>
                  )}

                  {error ? <span className="small" style={{ color: "#ff9b9b" }}>{error}</span> : null}
                </div>
              );
            })}
          </div>
        </Card>

        <Card title="Window" hint="drag to pan · wheel to zoom">
          <div className="grid-fields">
            {(["xMin", "xMax", "yMin", "yMax"] as const).map((key) => (
              <Field key={key} label={key}>
                <input
                  className="input"
                  value={Number(view[key].toPrecision(8))}
                  onChange={(e) => updateViewField(key, e.target.value)}
                />
              </Field>
            ))}
          </div>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="btn btn-sm" onClick={() => setView(DEFAULT_VIEW)}>
              Reset view
            </button>
            <button className="btn btn-sm" onClick={() => zoom(0.75)}>
              Zoom in
            </button>
            <button className="btn btn-sm" onClick={() => zoom(1.33)}>
              Zoom out
            </button>
          </div>
        </Card>

        <Card title="Grid">
          <div className="stack">
            <label className="row small">
              <input
                type="checkbox"
                checked={options.grid}
                onChange={(e) => setOptions({ ...options, grid: e.target.checked })}
              />
              Gridlines
            </label>
            <label className="row small">
              <input
                type="checkbox"
                checked={options.labels}
                onChange={(e) => setOptions({ ...options, labels: e.target.checked })}
              />
              Axis labels
            </label>
            <label className="row small">
              <input
                type="checkbox"
                checked={options.minorGrid}
                onChange={(e) => setOptions({ ...options, minorGrid: e.target.checked })}
              />
              Minor subdivisions
            </label>
            <select
              className="select"
              value={options.gridStyle}
              onChange={(e) =>
                setOptions({ ...options, gridStyle: e.target.value as "lines" | "dots" })
              }
            >
              <option value="lines">Grid style: lines</option>
              <option value="dots">Grid style: minimal</option>
            </select>
          </div>
        </Card>

        {detectedParams.length > 0 && (
          <Card title="Parameters" hint={`${detectedParams.length} detected`}>
            <div className="row" style={{ marginBottom: 8 }}>
              <button
                className="btn btn-sm"
                onClick={() => setAnimateParams((value) => !value)}
                title="Animate every parameter inside its range"
              >
                {animateParams ? "■ Stop" : "▶ Play"}
              </button>
              <button className="btn btn-sm" onClick={() => setParamOverrides({})}>
                Reset
              </button>
            </div>
            <div className="stack">
              {detectedParams.map((spec) => {
                const override = paramOverrides[spec.name] ?? {};
                const value = override.value ?? spec.value;
                const min = override.min ?? spec.min;
                const max = override.max ?? spec.max;
                const step = override.step ?? spec.step;
                return (
                  <div className="stack" key={spec.name} style={{ gap: 4 }}>
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <span className="mono small">
                        {spec.name} = {value.toFixed(3)}
                      </span>
                      <input
                        className="input"
                        type="number"
                        value={Number(value.toFixed(4))}
                        step={step}
                        onChange={(e) => {
                          const next = Number(e.target.value);
                          if (Number.isFinite(next)) updateParam(spec.name, { value: next });
                        }}
                        style={{ width: 88 }}
                        aria-label={`${spec.name} value`}
                      />
                    </div>
                    <input
                      type="range"
                      min={min}
                      max={max}
                      step={step}
                      value={value}
                      onChange={(e) => updateParam(spec.name, { value: Number(e.target.value) })}
                      aria-label={`${spec.name} slider`}
                    />
                    <div className="row">
                      {(
                        [
                          ["min", min],
                          ["max", max],
                          ["step", step]
                        ] as const
                      ).map(([label, current]) => (
                        <label className="small muted" key={label} style={{ gap: 4 }}>
                          {label}
                          <input
                            className="input"
                            type="number"
                            value={current}
                            onChange={(e) => {
                              const next = Number(e.target.value);
                              if (Number.isFinite(next)) updateParam(spec.name, { [label]: next });
                            }}
                            style={{ width: 68 }}
                          />
                        </label>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          </Card>
        )}
      </div>

      <div className="graph-main">
        <div className="graph-toolbar">
          <span className="chip">x: [{view.xMin.toPrecision(4)}, {view.xMax.toPrecision(4)}]</span>
          <span className="chip">y: [{view.yMin.toPrecision(4)}, {view.yMax.toPrecision(4)}]</span>
          <div className="spacer" />
          <button
            className="btn btn-sm"
            onClick={() => setAnimate((v) => !v)}
            title="Animate parametric and polar curves"
          >
            {animate ? "■ Stop" : "▶ Animate"}
          </button>
          <label className="row small muted">
            <input
              type="checkbox"
              checked={showIntersections}
              onChange={(e) => setShowIntersections(e.target.checked)}
            />
            intersections
          </label>
          <label className="row small muted">
            <input type="checkbox" checked={showPois} onChange={(e) => setShowPois(e.target.checked)} />
            POIs
          </label>
          <div className="export-row">
            <button className="btn btn-sm" onClick={() => doExport("png")}>
              PNG
            </button>
            <button className="btn btn-sm" onClick={() => doExport("png-transparent")} title="Transparent background">
              PNG α
            </button>
            <button className="btn btn-sm" onClick={() => doExport("svg")}>
              SVG
            </button>
            <button className="btn btn-sm" onClick={() => doExport("csv")}>
              CSV
            </button>
            <button className="btn btn-sm" onClick={() => doExport("pdf")}>
              PDF
            </button>
          </div>
        </div>

        <div className="graph-canvas-wrap" ref={wrapRef}>
          <canvas
            ref={canvasRef}
            className={`graph-canvas ${panning ? "is-panning" : ""}`}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerLeave={() => {
              endDrag();
              clickRef.current = null;
              setReadout(null);
            }}
            onDoubleClick={() => setView(DEFAULT_VIEW)}
          />
          <div className="graph-readout">
            {readout ? (
              <>
                <span>x {readout.x.toFixed(4)}</span>
                <span>y {readout.y.toFixed(4)}</span>
                {selectedPoi ? <span className="muted">{selectedPoi.label}</span> : null}
                <span className="muted">Δx {scene?.xStep.toPrecision(2)}</span>
              </>
            ) : (
              <span className="muted">
                {size.width}×{size.height} · {display.decimals} dp
              </span>
            )}
          </div>
        </div>

        <div className="row" style={{ justifyContent: "space-between" }}>
          <div className="legend">
            {(scene?.legend ?? []).map((item, index) => (
              <span className="legend-item" key={`${item.label}-${index}`}>
                <span className="legend-line" style={{ background: item.color }} />
                {item.label}
              </span>
            ))}
          </div>
          {status ? <span className="small muted">{status}</span> : null}
        </div>

        {showPois && (
          <Card title="Points of interest" hint={`${pois.length} in view · click to snap`}>
            {pois.length === 0 ? (
              <p className="small muted" style={{ margin: 0 }}>
                No roots, extrema, intercepts or intersections were found in this window.
              </p>
            ) : (
              <div className="pill-row">
                {pois.slice(0, 18).map((poi, index) => (
                  <button
                    key={`${poi.kind}-${poi.x}-${index}`}
                    className="chip"
                    style={{
                      borderColor:
                        selectedPoi &&
                        selectedPoi.kind === poi.kind &&
                        selectedPoi.x === poi.x &&
                        selectedPoi.y === poi.y
                          ? "rgba(78, 216, 195, 0.75)"
                          : undefined
                    }}
                    onClick={() => {
                      setSelectedPoi(poi);
                      setReadout({ x: poi.x, y: poi.y });
                      setView((current) => {
                        const halfX = (current.xMax - current.xMin) / 2;
                        const halfY = (current.yMax - current.yMin) / 2;
                        return clampView({
                          xMin: poi.x - halfX,
                          xMax: poi.x + halfX,
                          yMin: poi.y - halfY,
                          yMax: poi.y + halfY
                        }) ?? current;
                      });
                    }}
                    title={poi.label}
                  >
                    {poi.label}
                  </button>
                ))}
              </div>
            )}
          </Card>
        )}

        {showIntersections && (
          <Card title="Intersections" hint="f(x) = g(x), bisection refined">
            {intersections.length === 0 ? (
              <p className="small muted" style={{ margin: 0 }}>
                No intersections found between visible function layers in this window.
              </p>
            ) : (
              <div className="pill-row">
                {intersections.slice(0, 24).map((p, i) => (
                  <span className="chip" key={i}>
                    ({p.x.toFixed(6)}, {p.y.toFixed(6)})
                  </span>
                ))}
              </div>
            )}
          </Card>
        )}

        {Object.keys(errors).length > 0 && (
          <Note tone="warn">
            Some layers could not be plotted: {Object.values(errors).join(" · ")}
          </Note>
        )}

        {Object.keys(notices).length > 0 && (
          <Note tone="info">{Object.values(notices).join(" · ")}</Note>
        )}
      </div>
    </div>
  );
}
