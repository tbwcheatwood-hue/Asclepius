import { describe, expect, it } from "vitest";
import {
  buildScene,
  detectParameters,
  findPointsOfInterest,
  implicitCurvePoints,
  inequalityHolds,
  nearestPoi,
  parametricCurvePoints,
  parseInequality,
  polarCurvePoints,
  sceneToCsv
} from "../graph2d";
import type { GraphLayer, Viewport } from "../graph2d";

const view: Viewport = { xMin: -6, xMax: 6, yMin: -6, yMax: 6 };
const size = { width: 400, height: 300 };

function layer(patch: Partial<GraphLayer>): GraphLayer {
  return {
    id: "layer-test",
    kind: "function",
    color: "#4ed8c3",
    visible: true,
    f: "",
    g: "",
    data: "",
    t0: 0,
    t1: Math.PI * 2,
    derive: "none",
    ...patch
  };
}

describe("2D graphing upgrades", () => {
  it("draws x^2 + y^2 = 16 on the radius-4 circle with marching squares", () => {
    const points = implicitCurvePoints("x^2 + y^2 = 16", view, "rad", 80);
    expect(points.length).toBeGreaterThan(80);
    for (const point of points) {
      expect(Math.abs(Math.hypot(point.x, point.y) - 4)).toBeLessThan(0.3);
    }
  });

  it("samples a polar cardioid", () => {
    const points = polarCurvePoints("1 + cos(theta)", 0, Math.PI * 2, "rad", 400);
    expect(points.length).toBeGreaterThan(380);
    const maxX = Math.max(...points.map((p) => p.x));
    const minX = Math.min(...points.map((p) => p.x));
    expect(maxX).toBeCloseTo(2, 1);
    expect(minX).toBeCloseTo(-0.25, 1);
  });

  it("samples a parametric circle", () => {
    const points = parametricCurvePoints("cos(t)", "sin(t)", 0, Math.PI * 2, "rad", 400);
    expect(points.length).toBeGreaterThan(380);
    for (const point of points) {
      expect(Math.hypot(point.x, point.y)).toBeCloseTo(1, 3);
    }
  });

  it("parses inequalities and classifies points", () => {
    const spec = parseInequality("y <= x^2");
    expect(spec).toEqual({ relation: "<=", expression: "x^2" });
    if (!spec) throw new Error("unreachable");
    expect(inequalityHolds(spec, 0, 1)).toBe(true);
    expect(inequalityHolds(spec, 2, 1)).toBe(false);

    const above = parseInequality("y > 3");
    if (!above) throw new Error("unreachable");
    expect(inequalityHolds(above, 4, 3)).toBe(true);
    expect(inequalityHolds(above, 3, 3)).toBe(false);
    expect(parseInequality("x <= 2")).toBeNull();
  });

  it("shades an inequality region in the scene", () => {
    const scene = buildScene(
      view,
      size,
      [layer({ kind: "inequality", f: "y <= 0.5*x" })],
      { grid: false, labels: false, minorGrid: false, gridStyle: "lines" },
      "rad"
    );
    expect(scene.fills).toHaveLength(1);
    expect(scene.fills[0].d.endsWith("Z")).toBe(true);
    expect(scene.legend[0].label).toBe("y <= 0.5*x");
  });

  it("detects free parameters but not the plot variable", () => {
    const specs = detectParameters([
      layer({ f: "a*sin(b*x+c)" }),
      layer({ id: "other", f: "x^2" })
    ]);
    expect(specs.map((spec) => spec.name)).toEqual(["a", "b", "c"]);
    expect(specs.every((spec) => spec.min === -5 && spec.step === 0.1)).toBe(true);
  });

  it("finds roots and a local minimum", () => {
    const pois = findPointsOfInterest([layer({ f: "x^2 - 4" })], view, "rad");
    const roots = pois.filter((poi) => poi.kind === "root").map((poi) => poi.x).sort((a, b) => a - b);
    expect(roots).toHaveLength(2);
    expect(roots[0]).toBeCloseTo(-2, 2);
    expect(roots[1]).toBeCloseTo(2, 2);
    const extrema = pois.filter((poi) => poi.kind === "extremum");
    expect(extrema).toHaveLength(1);
    expect(extrema[0].x).toBeCloseTo(0, 1);
    expect(extrema[0].y).toBeCloseTo(-4, 1);
    expect(pois.some((poi) => poi.kind === "intercept" && Math.abs(poi.y + 4) < 1e-6)).toBe(true);
  });

  it("snaps to the nearest point of interest within a tolerance", () => {
    const poi = { kind: "root" as const, x: 1, y: 0, label: "root", layer: "x" };
    expect(nearestPoi([poi], 1.01, 0.01, 0.05)?.poi).toBe(poi);
    expect(nearestPoi([poi], 3, 3, 0.05)).toBeNull();
  });

  it("builds a slope field and exports samples as CSV", () => {
    const slope = layer({ kind: "slope", f: "x - y", solutions: [{ x0: 0, y0: 1 }] });
    const scene = buildScene(
      view,
      size,
      [slope],
      { grid: false, labels: false, minorGrid: false, gridStyle: "lines" },
      "rad"
    );
    expect(scene.paths.length).toBeGreaterThan(300);
    expect(scene.legend[0].label).toContain("y' = x - y");

    const csv = sceneToCsv([layer({ f: "sin(x)" })], view, "rad", {}, 20);
    const lines = csv.split("\n");
    expect(lines[0]).toBe("layer,kind,x,y");
    expect(lines).toHaveLength(22);
    expect(lines[1]).toContain('"sin(x)",function,');
  });

  it("threads slider parameters into layer sampling", () => {
    const withParam = layer({ f: "a*x" });
    const flat = buildScene(
      view,
      size,
      [withParam],
      { grid: false, labels: false, minorGrid: false, gridStyle: "lines" },
      "rad",
      1,
      [],
      { params: {} }
    );
    const sloped = buildScene(
      view,
      size,
      [withParam],
      { grid: false, labels: false, minorGrid: false, gridStyle: "lines" },
      "rad",
      1,
      [],
      { params: { a: 2 } }
    );
    // No value for `a` means every sample is undefined, so the layer reports a
    // notice instead of drawing a line at y = 0.
    expect(flat.paths).toHaveLength(0);
    expect(Object.keys(flat.notices)).toHaveLength(1);
    expect(sloped.paths.length).toBeGreaterThan(0);
  });
});
