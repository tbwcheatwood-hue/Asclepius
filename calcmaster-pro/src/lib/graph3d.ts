// 3D surface plotting: z = f(x, y), projected with a perspective camera and
// painter's-algorithm depth sorting. The scene is data, so canvas, SVG and PDF
// exporters all render the same mesh.

import { AngleMode, compile } from "./expr";
import { buildPdf, canvasToJpeg } from "./pdf";
import { saveFile } from "./save";

export interface Size3D {
  width: number;
  height: number;
}

export interface SurfaceSettings {
  expr: string;
  angleMode: AngleMode;
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
  resolution: number;
  yaw: number;
  pitch: number;
  zoom: number;
  wireframe: boolean;
  /** Cap the mesh while the user is dragging so orbiting stays at 60 FPS. */
  lod?: number;
  /** Project the height field onto the base plane as a heat map. */
  projection?: "none" | "contour";
  slice?: "none" | "x" | "y" | "z";
  sliceAt?: number;
}

export interface Quad3D {
  points: { x: number; y: number }[];
  depth: number;
  fill: string;
  stroke: string;
  kind?: "surface" | "contour" | "slice";
}

export interface Scene3D {
  width: number;
  height: number;
  quads: Quad3D[];
  axes: { x1: number; y1: number; x2: number; y2: number }[];
  labels: { x: number; y: number; text: string }[];
  zMin: number;
  zMax: number;
  /** Mesh resolution actually used for this frame (after any LOD cap). */
  resolution: number;
  grid?: { x: number[]; y: number[]; z: number[][] };
  projection?: "none" | "contour";
  slice?: { axis: "x" | "y" | "z"; value: number; points: { x: number; y: number }[] } | null;
  error?: string;
}

const BACKGROUND = "#070c14";
const AXIS = "rgba(150, 175, 210, 0.35)";
const LABEL = "#8b99b0";

const compiledCache = new Map<string, (vars: Record<string, number>) => { re: number; im: number }>();
function getFn(expr: string, mode: AngleMode) {
  const key = `${mode}|${expr}`;
  const hit = compiledCache.get(key);
  if (hit) return hit;
  const fn = compile(expr, mode);
  if (compiledCache.size > 60) compiledCache.clear();
  compiledCache.set(key, fn);
  return fn;
}

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

export function buildScene3D(size: Size3D, settings: SurfaceSettings): Scene3D {
  const width = Math.max(160, size.width);
  const height = Math.max(160, size.height);
  const requested = clamp(Math.round(settings.resolution), 8, 90);
  const n = settings.lod
    ? clamp(Math.min(requested, Math.round(settings.lod)), 8, requested)
    : requested;
  const base: Scene3D = {
    width,
    height,
    quads: [],
    axes: [],
    labels: [],
    zMin: 0,
    zMax: 0,
    resolution: n
  };

  let fn: (vars: Record<string, number>) => { re: number; im: number };
  try {
    fn = getFn(settings.expr, settings.angleMode);
  } catch (error) {
    return { ...base, error: error instanceof Error ? error.message : "Invalid expression" };
  }

  const zValues: number[][] = [];
  const xs = Array.from({ length: n + 1 }, (_, i) => settings.xMin + ((settings.xMax - settings.xMin) * i) / n);
  const ys = Array.from({ length: n + 1 }, (_, j) => settings.yMin + ((settings.yMax - settings.yMin) * j) / n);
  let zMin = Infinity;
  let zMax = -Infinity;

  for (let j = 0; j <= n; j++) {
    const row: number[] = [];
    const y = ys[j];
    for (let i = 0; i <= n; i++) {
      const x = xs[i];
      let z = NaN;
      try {
        const value = fn({ x, y });
        if (Number.isFinite(value.re) && Math.abs(value.im) < 1e-9) z = value.re;
      } catch {
        z = NaN;
      }
      if (Number.isFinite(z)) {
        zMin = Math.min(zMin, z);
        zMax = Math.max(zMax, z);
      }
      row.push(z);
    }
    zValues.push(row);
  }

  if (!Number.isFinite(zMin) || !Number.isFinite(zMax)) {
    return { ...base, error: "No finite values in this window — widen the x/y range." };
  }
  if (Math.abs(zMax - zMin) < 1e-12) {
    // A constant surface (z = 4) has no vertical extent to normalise against;
    // pad symmetrically so the plane sits in the middle of the box instead of
    // being pinned to the bottom by a one-sided +1.
    zMin -= 0.5;
    zMax += 0.5;
  }

  const cx = width / 2;
  const cy = height / 2 + height * 0.04;
  const scale = Math.min(width, height) * 0.3 * settings.zoom;
  const cosYaw = Math.cos(settings.yaw);
  const sinYaw = Math.sin(settings.yaw);
  const cosPitch = Math.cos(settings.pitch);
  const sinPitch = Math.sin(settings.pitch);

  const project = (x: number, y: number, z: number) => {
    const x1 = x * cosYaw - y * sinYaw;
    const y1 = x * sinYaw + y * cosYaw;
    const y2 = y1 * cosPitch + z * sinPitch;
    const z2 = -y1 * sinPitch + z * cosPitch;
    const persp = 3.4 / (3.4 + (0.95 - z2));
    return { x: cx + x1 * scale * persp, y: cy - y2 * scale * persp, depth: z2 };
  };

  const normX = (i: number) => -1 + (2 * i) / n;
  const normY = (j: number) => -1 + (2 * j) / n;
  const normZ = (z: number) => ((z - zMin) / (zMax - zMin)) * 1.3 - 0.65;

  const light = { x: 0.38, y: -0.5, z: 0.78 };
  const lightLen = Math.hypot(light.x, light.y, light.z);

  const quads: Quad3D[] = [];
  for (let j = 0; j < n; j++) {
    for (let i = 0; i < n; i++) {
      const z00 = zValues[j][i];
      const z10 = zValues[j][i + 1];
      const z11 = zValues[j + 1][i + 1];
      const z01 = zValues[j + 1][i];
      if (![z00, z10, z11, z01].every(Number.isFinite)) continue;

      const x0 = normX(i);
      const x1 = normX(i + 1);
      const y0 = normY(j);
      const y1 = normY(j + 1);
      const nz00 = normZ(z00);
      const nz10 = normZ(z10);
      const nz11 = normZ(z11);
      const nz01 = normZ(z01);

      const p00 = project(x0, y0, nz00);
      const p10 = project(x1, y0, nz10);
      const p11 = project(x1, y1, nz11);
      const p01 = project(x0, y1, nz01);

      const ux = x1 - x0;
      const uy = 0;
      const uz = nz10 - nz00;
      const vx = 0;
      const vy = y1 - y0;
      const vz = nz01 - nz00;
      const nx = uy * vz - uz * vy;
      const ny = uz * vx - ux * vz;
      const nz = ux * vy - uy * vx;
      const nLen = Math.hypot(nx, ny, nz) || 1;
      const lambert = Math.abs((nx * light.x + ny * light.y + nz * light.z) / (nLen * lightLen));
      const intensity = 0.42 + 0.58 * lambert;

      const zAvg = (z00 + z10 + z11 + z01) / 4;
      const t = clamp((zAvg - zMin) / (zMax - zMin), 0, 1);
      const hue = 196 - 156 * t;
      const lightness = clamp(20 + 36 * intensity, 12, 68);
      const fill = `hsl(${hue.toFixed(0)}, 72%, ${lightness.toFixed(0)}%)`;
      const stroke = settings.wireframe ? `hsla(${hue.toFixed(0)}, 80%, 78%, 0.55)` : "rgba(4, 8, 14, 0.28)";

      quads.push({
        points: [p00, p10, p11, p01],
        depth: (p00.depth + p10.depth + p11.depth + p01.depth) / 4,
        fill,
        stroke
      });
    }
  }

  // Optional heat-map projection of the same height field on the base plane.
  const projection = settings.projection === "contour" ? "contour" : "none";
  const baseZ = -0.78;
  if (projection === "contour") {
    for (let j = 0; j < n; j++) {
      for (let i = 0; i < n; i++) {
        const z00 = zValues[j][i];
        const z10 = zValues[j][i + 1];
        const z11 = zValues[j + 1][i + 1];
        const z01 = zValues[j + 1][i];
        if (![z00, z10, z11, z01].every(Number.isFinite)) continue;
        const zAvg = (z00 + z10 + z11 + z01) / 4;
        const t = clamp((zAvg - zMin) / (zMax - zMin), 0, 1);
        const hue = (196 - 156 * t).toFixed(0);
        const p00 = project(normX(i), normY(j), baseZ);
        const p10 = project(normX(i + 1), normY(j), baseZ);
        const p11 = project(normX(i + 1), normY(j + 1), baseZ);
        const p01 = project(normX(i), normY(j + 1), baseZ);
        quads.push({
          points: [p00, p10, p11, p01],
          depth: (p00.depth + p10.depth + p11.depth + p01.depth) / 4,
          fill: `hsla(${hue}, 72%, 46%, 0.85)`,
          stroke: "rgba(4, 8, 14, 0.25)",
          kind: "contour"
        });
      }
    }
  }

  // Optional translucent slice plane through the volume.
  const sliceAxis = settings.slice && settings.slice !== "none" ? settings.slice : null;
  let slice: Scene3D["slice"] = null;
  let sliceLabel: { x: number; y: number; text: string } | null = null;
  if (sliceAxis) {
    const rawValue = Number.isFinite(settings.sliceAt ?? NaN) ? (settings.sliceAt as number) : 0;
    const boxHit = 1.12;
    const lowZ = -0.78;
    const highZ = 0.78;
    let points: { x: number; y: number }[];
    if (sliceAxis === "x") {
      const nx = clamp(((rawValue - settings.xMin) / (settings.xMax - settings.xMin)) * 2 - 1, -1, 1);
      points = [
        project(nx, -boxHit, lowZ),
        project(nx, boxHit, lowZ),
        project(nx, boxHit, highZ),
        project(nx, -boxHit, highZ)
      ];
      sliceLabel = { x: points[0].x + 12, y: points[0].y - 6, text: `x = ${rawValue.toPrecision(4)}` };
    } else if (sliceAxis === "y") {
      const ny = clamp(((rawValue - settings.yMin) / (settings.yMax - settings.yMin)) * 2 - 1, -1, 1);
      points = [
        project(-boxHit, ny, lowZ),
        project(boxHit, ny, lowZ),
        project(boxHit, ny, highZ),
        project(-boxHit, ny, highZ)
      ];
      sliceLabel = { x: points[0].x + 12, y: points[0].y - 6, text: `y = ${rawValue.toPrecision(4)}` };
    } else {
      const nz = clamp(normZ(rawValue), lowZ, highZ);
      points = [
        project(-boxHit, -boxHit, nz),
        project(boxHit, -boxHit, nz),
        project(boxHit, boxHit, nz),
        project(-boxHit, boxHit, nz)
      ];
      sliceLabel = { x: points[0].x + 12, y: points[0].y - 6, text: `z = ${rawValue.toPrecision(4)}` };
    }
    quads.push({
      points,
      depth: points.reduce((sum, p) => sum + (p as { depth?: number }).depth!, 0) / points.length,
      fill: "rgba(78, 216, 195, 0.16)",
      stroke: "rgba(78, 216, 195, 0.7)",
      kind: "slice"
    });
    slice = { axis: sliceAxis, value: rawValue, points };
  }

  quads.sort((a, b) => a.depth - b.depth);

  const box = 1.12;
  const lowZ = -0.78;
  const highZ = 0.78;
  const corners: Record<string, { x: number; y: number }> = {
    "0,0,lo": project(-box, -box, lowZ),
    "1,0,lo": project(box, -box, lowZ),
    "1,1,lo": project(box, box, lowZ),
    "0,1,lo": project(-box, box, lowZ),
    "0,0,hi": project(-box, -box, highZ),
    "1,0,hi": project(box, -box, highZ),
    "1,1,hi": project(box, box, highZ),
    "0,1,hi": project(-box, box, highZ)
  };
  const edge = (a: keyof typeof corners, b: keyof typeof corners) => ({
    x1: corners[a].x,
    y1: corners[a].y,
    x2: corners[b].x,
    y2: corners[b].y
  });
  const axes = [
    edge("0,0,lo", "1,0,lo"),
    edge("1,0,lo", "1,1,lo"),
    edge("1,1,lo", "0,1,lo"),
    edge("0,1,lo", "0,0,lo"),
    edge("0,0,hi", "1,0,hi"),
    edge("1,0,hi", "1,1,hi"),
    edge("1,1,hi", "0,1,hi"),
    edge("0,1,hi", "0,0,hi"),
    edge("0,0,lo", "0,0,hi"),
    edge("1,0,lo", "1,0,hi"),
    edge("1,1,lo", "1,1,hi"),
    edge("0,1,lo", "0,1,hi")
  ];

  const labels = [
    { x: corners["1,0,lo"].x + 8, y: corners["1,0,lo"].y + 12, text: "x" },
    { x: corners["0,1,lo"].x - 10, y: corners["0,1,lo"].y + 12, text: "y" },
    { x: corners["0,0,hi"].x - 12, y: corners["0,0,hi"].y - 8, text: "z" }
  ];
  if (sliceLabel) labels.push(sliceLabel);

  return {
    width,
    height,
    quads,
    axes,
    labels,
    zMin,
    zMax,
    resolution: n,
    grid: { x: xs, y: ys, z: zValues },
    projection,
    slice
  };
}

export function drawScene3D(
  ctx: CanvasRenderingContext2D,
  scene: Scene3D,
  options: { transparent?: boolean } = {}
): void {
  ctx.save();
  if (!options.transparent) {
    ctx.fillStyle = BACKGROUND;
    ctx.fillRect(0, 0, scene.width, scene.height);
  }

  ctx.strokeStyle = AXIS;
  ctx.lineWidth = 1;
  for (const axis of scene.axes) {
    ctx.beginPath();
    ctx.moveTo(axis.x1, axis.y1);
    ctx.lineTo(axis.x2, axis.y2);
    ctx.stroke();
  }

  for (const quad of scene.quads) {
    ctx.beginPath();
    ctx.moveTo(quad.points[0].x, quad.points[0].y);
    for (let i = 1; i < quad.points.length; i++) ctx.lineTo(quad.points[i].x, quad.points[i].y);
    ctx.closePath();
    ctx.fillStyle = quad.fill;
    ctx.fill();
    ctx.strokeStyle = quad.stroke;
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  ctx.fillStyle = LABEL;
  ctx.font = "italic 12px ui-monospace, monospace";
  ctx.textAlign = "center";
  for (const label of scene.labels) {
    ctx.fillText(label.text, label.x, label.y);
  }
  ctx.restore();
}

const escText = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

export function scene3DToSvg(scene: Scene3D, title = "CalcMaster Pro surface"): string {
  const parts: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${scene.width}" height="${scene.height}" ` +
      `viewBox="0 0 ${scene.width} ${scene.height}" role="img">`,
    `<title>${escText(title)}</title>`,
    `<rect width="${scene.width}" height="${scene.height}" fill="${BACKGROUND}"/>`
  ];
  for (const axis of scene.axes) {
    parts.push(
      `<line x1="${axis.x1.toFixed(2)}" y1="${axis.y1.toFixed(2)}" x2="${axis.x2.toFixed(2)}" ` +
        `y2="${axis.y2.toFixed(2)}" stroke="${AXIS}" stroke-width="1"/>`
    );
  }
  for (const quad of scene.quads) {
    const pts = quad.points.map((p) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" ");
    parts.push(
      `<polygon points="${pts}" fill="${quad.fill}" stroke="${quad.stroke}" stroke-width="1"/>`
    );
  }
  for (const label of scene.labels) {
    parts.push(
      `<text x="${label.x.toFixed(2)}" y="${label.y.toFixed(2)}" fill="${LABEL}" ` +
        `font-family="ui-monospace, Menlo, monospace" font-size="12" font-style="italic" text-anchor="middle">${escText(label.text)}</text>`
    );
  }
  parts.push("</svg>");
  return parts.join("\n");
}

export function renderScene3DToCanvas(
  scene: Scene3D,
  scale = 2,
  options: { transparent?: boolean } = {}
): HTMLCanvasElement {
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(scene.width * scale);
  canvas.height = Math.round(scene.height * scale);
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas 2D is unavailable");
  ctx.scale(scale, scale);
  drawScene3D(ctx, scene, options);
  return canvas;
}

/** Sampled surface as CSV, one x,y,z triple per row (undefined points skipped). */
export function scene3DToCsv(scene: Scene3D): string {
  const grid = scene.grid;
  if (!grid) return "x,y,z";
  const lines: string[] = ["x,y,z"];
  grid.y.forEach((y, j) => {
    grid.x.forEach((x, i) => {
      const z = grid.z[j]?.[i];
      if (Number.isFinite(z)) lines.push(`${x},${y},${z}`);
    });
  });
  return lines.join("\n");
}

export async function exportScene3DCsv(
  scene: Scene3D,
  filename = "calcmaster-surface.csv"
): Promise<string> {
  return saveFile(filename, scene3DToCsv(scene));
}

export async function exportScene3DPng(
  scene: Scene3D,
  filename = "calcmaster-surface.png",
  options: { transparent?: boolean } = {}
): Promise<string> {
  const canvas = renderScene3DToCanvas(scene, 2, options);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("PNG encoding failed");
  return saveFile(filename, blob);
}

export async function exportScene3DSvg(scene: Scene3D, filename = "calcmaster-surface.svg"): Promise<string> {
  return saveFile(filename, scene3DToSvg(scene));
}

export async function exportScene3DPdf(scene: Scene3D, filename = "calcmaster-surface.pdf"): Promise<string> {
  const canvas = renderScene3DToCanvas(scene, 2);
  const jpeg = await canvasToJpeg(canvas);
  const blob = await buildPdf(jpeg, canvas.width, canvas.height);
  return saveFile(filename, blob);
}
