// 3D surface workspace for z = f(x, y).

import { useEffect, useMemo, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import type { AngleMode } from "../lib/expr";
import {
  Scene3D,
  SurfaceSettings,
  buildScene3D,
  drawScene3D,
  exportScene3DCsv,
  exportScene3DPdf,
  exportScene3DPng,
  exportScene3DSvg
} from "../lib/graph3d";
import { loadGraph3D, saveGraph3D } from "../lib/panelState";
import { Card, Field, Note } from "./ui";

const PRESETS: { label: string; expr: string; range: number }[] = [
  { label: "Ripple", expr: "sin(x) * cos(y)", range: 5 },
  { label: "Saddle", expr: "x^2 - y^2", range: 3 },
  { label: "Gaussian", expr: "3 * exp(-(x^2 + y^2) / 2)", range: 4 },
  { label: "Monkey saddle", expr: "x^3 - 3*x*y^2", range: 2 },
  { label: "Bowl", expr: "x^2 + y^2", range: 3 }
];

const DEFAULT_SETTINGS: SurfaceSettings = {
  expr: "sin(x) * cos(y)",
  angleMode: "rad",
  xMin: -5,
  xMax: 5,
  yMin: -5,
  yMax: 5,
  resolution: 48,
  yaw: -0.65,
  pitch: 0.52,
  zoom: 1,
  wireframe: false,
  projection: "none",
  slice: "none",
  sliceAt: 0
};

export function Graph3DPanel({ angleMode }: { angleMode: AngleMode }) {
  const stored = useMemo(loadGraph3D, []);
  const [settings, setSettings] = useState<SurfaceSettings>({
    ...DEFAULT_SETTINGS,
    angleMode,
    ...(stored ?? {})
  });

  useEffect(() => {
    saveGraph3D(settings);
  }, [settings]);

  // The shell owns the angle mode; keep the surface in step with it.
  useEffect(() => {
    setSettings((current) =>
      current.angleMode === angleMode ? current : { ...current, angleMode }
    );
  }, [angleMode]);
  const [size, setSize] = useState({ width: 760, height: 460 });
  const [status, setStatus] = useState("");
  const [scene, setScene] = useState<Scene3D | null>(null);
  const [dragging, setDragging] = useState(false);
  const [transparent, setTransparent] = useState(false);

  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const sceneRef = useRef<Scene3D | null>(null);
  const dragRef = useRef<{ x: number; y: number; yaw: number; pitch: number } | null>(null);
  const pendingViewRef = useRef<{ yaw: number; pitch: number } | null>(null);
  const rotateFrameRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (rotateFrameRef.current !== null) cancelAnimationFrame(rotateFrameRef.current);
    },
    []
  );

  useEffect(() => {
    setSettings((current) => ({ ...current, angleMode }));
  }, [angleMode]);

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

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(size.width * dpr);
    canvas.height = Math.round(size.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    // While the pointer is down, cap the mesh: rotation stays at 60 FPS and the
    // full-resolution surface is rebuilt as soon as the drag ends.
    const effective = dragging ? { ...settings, lod: Math.min(settings.resolution, 28) } : settings;
    const built = buildScene3D(size, effective);
    sceneRef.current = built;
    setScene(built);
    drawScene3D(ctx, built);
  }, [size, settings, dragging]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const factor = Math.exp(-event.deltaY * 0.0012);
      setSettings((current) => ({
        ...current,
        zoom: Math.min(3.2, Math.max(0.35, current.zoom * factor))
      }));
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, []);

  const onPointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    try {
      (event.target as HTMLCanvasElement).setPointerCapture(event.pointerId);
    } catch {
      // Pointer capture is optional: dragging still works without it.
    }
    dragRef.current = {
      x: event.clientX,
      y: event.clientY,
      yaw: settings.yaw,
      pitch: settings.pitch
    };
    setDragging(true);
  };

  const endDrag = () => {
    dragRef.current = null;
    setDragging(false);
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    // Rotating rebuilds every quad; do it once per animation frame rather than
    // once per pointer event.
    pendingViewRef.current = {
      yaw: drag.yaw + dx * 0.008,
      pitch: Math.min(1.4, Math.max(0.05, drag.pitch + dy * 0.006))
    };
    if (rotateFrameRef.current === null) {
      rotateFrameRef.current = requestAnimationFrame(() => {
        rotateFrameRef.current = null;
        const pending = pendingViewRef.current;
        pendingViewRef.current = null;
        if (pending) setSettings((current) => ({ ...current, ...pending }));
      });
    }
  };

  const doExport = async (kind: "png" | "svg" | "pdf" | "csv") => {
    const current = sceneRef.current;
    if (!current) return;
    setStatus("Exporting…");
    try {
      const result =
        kind === "png"
          ? await exportScene3DPng(current, undefined, { transparent })
          : kind === "csv"
          ? await exportScene3DCsv(current)
          : kind === "svg"
          ? await exportScene3DSvg(current)
          : await exportScene3DPdf(current);
      setStatus(result === "cancelled" ? "Export cancelled." : `Exported ${kind.toUpperCase()}.`);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "Export failed.");
    }
  };

  const update = (patch: Partial<SurfaceSettings>) =>
    setSettings((current) => ({ ...current, ...patch }));

  return (
    <div className="graph">
      <div className="graph-side">
        <Card title="Surface" hint="z = f(x, y)">
          <label className="field">
            <span className="field-label">z(x, y) =</span>
            <input
              className="input"
              value={settings.expr}
              onChange={(e) => update({ expr: e.target.value })}
              spellCheck={false}
            />
          </label>
          <div className="pill-row" style={{ marginTop: 8 }}>
            {PRESETS.map((preset) => (
              <button
                key={preset.label}
                className="btn btn-sm"
                onClick={() =>
                  update({
                    expr: preset.expr,
                    xMin: -preset.range,
                    xMax: preset.range,
                    yMin: -preset.range,
                    yMax: preset.range
                  })
                }
              >
                {preset.label}
              </button>
            ))}
          </div>
        </Card>

        <Card title="Domain">
          <div className="grid-fields">
            {(["xMin", "xMax", "yMin", "yMax"] as const).map((key) => (
              <Field key={key} label={key}>
                <input
                  className="input"
                  value={settings[key]}
                  onChange={(e) => update({ [key]: Number(e.target.value) } as Partial<SurfaceSettings>)}
                />
              </Field>
            ))}
          </div>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="btn btn-sm" onClick={() => update({ resolution: Math.min(80, settings.resolution + 8) })}>
              finer mesh
            </button>
            <button className="btn btn-sm" onClick={() => update({ resolution: Math.max(16, settings.resolution - 8) })}>
              coarser
            </button>
          </div>
          <div className="small muted" style={{ marginTop: 6 }}>
            {settings.resolution} × {settings.resolution} quads ({settings.resolution ** 2} polygons)
          </div>
        </Card>

        <Card title="Style">
          <div className="stack">
            <label className="row small">
              <input
                type="checkbox"
                checked={settings.wireframe}
                onChange={(e) => update({ wireframe: e.target.checked })}
              />
              Wireframe edges
            </label>
            <div className="small muted">Height ramp</div>
            <div
              style={{
                height: 10,
                borderRadius: 5,
                background: "linear-gradient(90deg, hsl(196,72%,26%), hsl(120,72%,40%), hsl(40,72%,56%))"
              }}
            />
            <div className="row small muted" style={{ justifyContent: "space-between" }}>
              <span>z min</span>
              <span>z max</span>
            </div>
            <label className="field">
              <span className="field-label">Projection</span>
              <select
                className="select"
                value={settings.projection ?? "none"}
                onChange={(e) => update({ projection: e.target.value as "none" | "contour" })}
              >
                <option value="none">surface only</option>
                <option value="contour">contour heat map</option>
              </select>
            </label>
            <label className="field">
              <span className="field-label">Slice plane</span>
              <select
                className="select"
                value={settings.slice ?? "none"}
                onChange={(e) => update({ slice: e.target.value as SurfaceSettings["slice"] })}
              >
                <option value="none">off</option>
                <option value="x">x = constant</option>
                <option value="y">y = constant</option>
                <option value="z">z = constant</option>
              </select>
            </label>
            <Field label="slice at">
              <input
                className="input"
                value={settings.sliceAt ?? 0}
                disabled={(settings.slice ?? "none") === "none"}
                onChange={(e) => update({ sliceAt: Number(e.target.value) })}
              />
            </Field>
          </div>
        </Card>
      </div>

      <div className="graph-main">
        <div className="graph-toolbar">
          <span className="chip">
            z ∈ [{scene ? scene.zMin.toPrecision(4) : "—"}, {scene ? scene.zMax.toPrecision(4) : "—"}]
          </span>
          <span className="chip">rot {((settings.yaw * 180) / Math.PI).toFixed(0)}°</span>
          <span className="chip">mesh {scene ? `${scene.resolution}²` : "—"}</span>
          <div className="spacer" />
          <button
            className="btn btn-sm"
            onClick={() =>
              update({ yaw: -0.65, pitch: 0.52, zoom: 1 })
            }
          >
            Reset view
          </button>
          <div className="export-row">
            <button className="btn btn-sm" onClick={() => doExport("png")}>
              PNG
            </button>
            <button className="btn btn-sm" onClick={() => doExport("svg")}>
              SVG
            </button>
            <button className="btn btn-sm" onClick={() => doExport("pdf")}>
              PDF
            </button>
            <button className="btn btn-sm" onClick={() => doExport("csv")}>
              CSV
            </button>
            <label className="row small muted" title="Transparent PNG background">
              <input
                type="checkbox"
                checked={transparent}
                onChange={(e) => setTransparent(e.target.checked)}
              />
              alpha
            </label>
          </div>
        </div>

        <div className="graph-canvas-wrap" ref={wrapRef}>
          <canvas
            ref={canvasRef}
            className="graph-canvas"
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerLeave={endDrag}
            onDoubleClick={() => update({ yaw: -0.65, pitch: 0.52, zoom: 1 })}
          />
          <div className="graph-readout">
            <span>drag to rotate</span>
            <span className="muted">wheel to zoom</span>
          </div>
        </div>

        <div className="row" style={{ justifyContent: "space-between" }}>
          <span className="small muted">
            Perspective projection, painter&apos;s-algorithm depth sort, Lambert shading.
          </span>
          {status ? <span className="small muted">{status}</span> : null}
        </div>

        {scene?.error ? <Note tone="danger">{scene.error}</Note> : null}
      </div>
    </div>
  );
}
