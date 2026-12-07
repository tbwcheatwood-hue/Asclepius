<img src="src-tauri/icons/128x128.png" width="72" align="right" alt="CalcMaster Pro icon" />

# CalcMaster Pro

A scientific calculator and graphing workbench for the desktop — a real expression engine, a
canvas graph workspace with 2D and 3D plotting, and the analysis tools that usually live in a
separate app.

Built with **Tauri 2** (Rust host, system webview) and **React + TypeScript**. Everything runs
locally: no account, no network calls, no telemetry.

![CalcMaster Pro calculator](docs/screenshots/calculator.png)

---

## Contents

- [What's inside](#whats-inside)
- [Screenshots](#screenshots)
- [Getting started](#getting-started)
- [Calculator syntax](#calculator-syntax)
- [Graphing](#graphing)
- [3D surfaces](#3d-surfaces)
- [Analysis tools](#analysis-tools)
- [Keyboard](#keyboard)
- [How it is built](#how-it-is-built)
- [Precision and limits](#precision-and-limits)
- [Verification](#verification)
- [Packaging](#packaging)
- [License](#license)

---

## What's inside

| Section | Highlights |
| --- | --- |
| **Calculator** | Complex-aware expression parser, implicit multiplication, step-by-step trace, decimal / scientific / fraction / exact-constant results, warnings for division by zero and branch cuts |
| **Graphing** | `y = f(x)`, parametric, polar, implicit contours and scatter data on one canvas; pan, zoom, layer colours, derivative/integral overlays, intersection detection, curve animation, PNG/SVG/PDF export |
| **3D Surface** | `z = f(x, y)` on an adjustable mesh with orbit camera, perspective projection, depth sorting, Lambert shading and a height colour ramp |
| **Calculus** | Numerical derivatives and partials, definite integrals, two-sided limits, Taylor coefficients, Newton root finding — each answer keeps its method and checks |
| **Matrices** | Two matrices up to 4 × 4: sum, product, determinant, inverse, transpose, rank, trace, eigenvalues and eigenvectors |
| **Statistics** | Mean, median, mode, quartiles, IQR, variance and standard deviation, skewness, CV, histogram, one-sample t-test, normal and binomial distributions |
| **Complex** | Rectangular and polar arithmetic, modulus and argument, conjugate, nth roots |
| **Units** | Twelve unit categories with base-unit factors, affine temperature scales and dimensional labels |
| **Logic & Sets** | Truth tables up to six variables with tautology/contradiction detection, plus set union, intersection, difference, symmetric difference and subset tests |

---

## Screenshots

### Graphing

Layers stack with their own colours; the toolbar exports PNG, SVG or PDF at any window size.
Intersections are solved numerically and listed under the plot.

![Graphing workspace](docs/screenshots/graphing.png)

### 3D surfaces

Drag to orbit, wheel to zoom. The mesh is depth-sorted and shaded, so folds read correctly.
Surfaces can also be exported as vector SVG.

![3D surface workspace](docs/screenshots/surface-3d.png)

### Calculus

Numerical methods with their assumptions in view — derivative step sizes, quadrature panels,
and a trapezoid cross-check for every integral.

![Calculus workspace](docs/screenshots/calculus.png)

### Matrices

Determinants by LU, inverses by Gauss–Jordan, eigenvalues from the characteristic polynomial
solved with Durand–Kerner in complex arithmetic.

![Matrix workspace](docs/screenshots/matrices.png)

### Statistics

Descriptive statistics, a live histogram, a two-tailed t-test with its p-value, and normal and
binomial distribution helpers.

![Statistics workspace](docs/screenshots/statistics.png)

---

## Getting started

### Requirements

- **Node.js 20+**
- **Rust 1.77+** with the standard Tauri prerequisites:
  - **Linux:** `libwebkit2gtk-4.1-dev`, `libgtk-3-dev`, `librsvg2-dev`, `build-essential`
  - **Windows:** WebView2 (ships with Windows 10/11) and the MSVC build tools
  - **macOS:** Xcode command line tools

### Run

```bash
npm install

npm run dev            # browser preview at http://127.0.0.1:1420
npm run desktop        # native window with hot reload (tauri dev)
npm run desktop:build  # installer for the current platform (tauri build)
```

On Linux the build produces an AppImage and a `.deb`; Windows gets `.msi` and NSIS `.exe`;
macOS gets `.app` and `.dmg`. Each platform must be built on that platform (or with Tauri's
GitHub Action), because the webview is a system component.

---

## Calculator syntax

```
+  -  *  /  ^  !  %        arithmetic, factorials, percentages
2π   3(4+1)   2x           implicit multiplication
|x|                        absolute value
sin cos tan  asin acos atan  (degrees or radians)
sinh cosh tanh  asinh acosh atanh
ln  log  log10  log2  logb(b, x)  exp
sqrt  cbrt  root(n, x)  abs  arg  conj  re  im
floor ceil round sign  deg rad  gamma  fact
mod  gcd  lcm  ncr  npr  atan2  hypot  min  max
pi  e  tau  phi            constants
ans                        previous result
```

- `log(x)` is base 10; `log(base, x)` is any base.
- Powers are right-associative: `2^3^2 = 512`, and `-2^2 = -4`.
- Trigonometry follows the **RAD / DEG** switch in the header — every panel uses the same setting.
- Negative arguments that leave the real numbers are answered in ℂ: `sqrt(-4) = 2i`,
  `ln(-1) = iπ`, with a note that the principal branch was used.
- Every evaluation records its sub-expressions, shown in the **Step trace** card.

---

## Graphing

### Layer types

| Layer | You enter | Notes |
| --- | --- | --- |
| Function | `y = f(x)` | Oversample-friendly; can overlay `d/dx` or `∫ f(x) dx` as a dashed curve |
| Parametric | `x(t)`, `y(t)` with a `t` range | Animated by the **Animate** button |
| Polar | `r(θ)` with a `θ` range | `θ` is in the current angle mode |
| Implicit | `F(x, y)` and a target `c` | Marching-squares contours of `F = c` |
| Scatter | `x, y` per line | Paste CSV directly; `#` starts a comment |

### Interaction

- **Drag** the canvas to pan, **wheel** to zoom around the cursor, **double-click** to reset.
- X/Y ranges are editable, and zoom buttons work from the centre.
- Grid toggles: gridlines, minor subdivisions, axis labels, minimal style.
- Layer colour is editable per layer; the swatch is a native colour picker.
- **Intersections** solves `f(x) = g(x)` for every visible function pair by sign-change
  bracketing and bisection, then reports the coordinates.

### Export

- **PNG** — rendered at 2× the on-screen scene for crisp output.
- **SVG** — true vector paths, so it stays sharp at any size.
- **PDF** — a single page with the 2× rendering embedded (validated with `pdfinfo` and
  rendered with Ghostscript during development).

In the desktop build the save dialog is native and the bytes are written by a Rust command;
in the browser preview the file downloads normally.

---

## 3D surfaces

Enter `z = f(x, y)`, set the x/y domain, and adjust mesh resolution from 16 to 80 divisions.
Presets cover a ripple, saddle, Gaussian, monkey saddle and bowl. Drag to orbit, wheel to zoom,
double-click to reset the camera. Wireframe edges can be toggled, and the height ramp runs from
teal to amber. Export works in PNG, SVG (projected polygons) and PDF.

---

## Analysis tools

**Calculus** — derivative and partial derivative (central differences with Richardson
extrapolation), adaptive Simpson integration with a 20 000-strip trapezoid cross-check,
two-sided limit probing from ε = 10⁻² to 10⁻⁹, Taylor coefficients up to order 8, and
Newton–Raphson root finding with residual reporting.

**Matrices** — 2×2 to 4×4 grids; `A + B`, `A − B`, `A × B`, `det A`, `A⁻¹`, `Aᵀ`, rank, trace,
and eigenvalues with eigenvectors. Singular matrices are reported rather than fudged.

**Statistics** — paste any whitespace/comma-separated numbers; descriptive statistics update
live, with a histogram, a two-tailed one-sample t-test against a hypothesised mean, normal
pdf/CDF and binomial probabilities.

**Complex** — two operands in rectangular form, with every result shown in both rectangular and
polar notation, plus the nth roots spaced around a circle of radius |z|^(1/n).

**Units** — length, mass, time, temperature, area, volume, speed, energy, power, pressure,
angle and data. Conversions route through base units; temperature uses affine offsets so
0 °C → 32 °F is right.

**Logic & Sets** — Boolean expressions with `not`, `and`, `or`, `xor`, `implies`, `iff`, and
symbol alternatives (`¬ ∧ ∨ ⊕ → ↔`). Rows are classified as tautology, contradiction or
contingent. Set operations accept `{1, 2, 3}` or plain comma lists.

---

## Keyboard

| Key | Action |
| --- | --- |
| `Enter` | Evaluate the expression and commit it to history |
| `Esc` | Clear the expression |
| Click a history row | Reuse that expression |

The keypad has `sin cos tan ln log`, `√ x² xʸ n! π`, `( ) % ans e`, digits, `±`, and a full
`= evaluate` bar. Buttons insert at the caret, so expressions can be edited mid-string.

---

## How it is built

```
src/
  lib/
    complex.ts    complex arithmetic with principal branches
    special.ts    gamma, factorials, erf, incomplete beta, t/normal distributions
    expr.ts       tokenizer → parser → complex evaluator with a step trace
    format.ts     decimal / scientific / fraction / polar rendering
    exact.ts      continued-fraction rationals and closed-form recognition
    calculus.ts   derivatives, adaptive Simpson, limits, Taylor, Newton roots
    matrix.ts     LU, Gauss–Jordan, RREF, characteristic polynomial, Durand–Kerner
    stats.ts      descriptives, t-test, normal/binomial
    units.ts      unit table with dimensions and affine scales
    logic.ts      Boolean parser, truth tables, set operations
    graph2d.ts    sampling, ticks, scene building, canvas + SVG renderers
    graph3d.ts    surface mesh, camera, shading, SVG serialisation
    pdf.ts        minimal single-page PDF writer (JPEG XObject)
    save.ts       native save dialog in Tauri, download fallback in browsers
  components/     one panel per section, plus shared primitives
  App.tsx         navigation, settings and history persistence
src-tauri/        Tauri 2 host: window config, save command, icons
```

The graph scene is plain data — paths, ticks, labels — so the canvas renderer, the SVG export
and the PDF export all draw the same geometry. The 3D scene stores projected, depth-sorted
polygons for the same reason. Expressions are compiled once into a reusable evaluator, which
keeps implicit contours and dense meshes interactive.

---

## Precision and limits

- All arithmetic is IEEE-754 binary64 — roughly 15–16 significant digits. Values near 10⁻¹⁶
  are rounding noise, and heavy cancellation costs accuracy.
- Calculus, roots and Taylor coefficients are **numerical**, not symbolic. Singular or
  discontinuous integrands may need a split interval.
- Implicit contours are marching-squares approximations on a fixed grid; zooming in refines
  them only up to that resolution.
- The t-test assumes approximately normal data, and the reported p-value uses the t distribution.
- Nothing here replaces engineering, medical or financial verification. For high-stakes work,
  confirm with an independent tool.

---

## Verification

- `npm run typecheck` — strict TypeScript, no errors.
- `npm run build` — production bundle.
- `cargo test --lib` — native save command writes bytes and rejects invalid payloads.
- A 66-assertion numeric suite covered trig identities, logarithms, gamma/erf, statistical
  moments, determinants, eigenvalues, unit conversions, truth tables, derivatives, integrals,
  limits, contour sampling and surface meshing.
- Graph interactions were exercised live (wheel zoom, drag pan, 3D orbit) and all three export
  formats were produced and inspected — PNG signature, SVG markup, and a PDF that `pdfinfo`
  parsed and Ghostscript rendered.

---

## Packaging

```bash
npm run desktop:build
```

Artifacts land in `src-tauri/target/release/bundle/`:

| Platform | Formats |
| --- | --- |
| Linux | `.AppImage`, `.deb` |
| Windows | `.msi`, NSIS `.exe` |
| macOS | `.dmg`, `.app` |

The Linux `.deb` declares `libwebkit2gtk-4.1-0` and `libgtk-3-0`. Building for iOS or Android
additionally needs the mobile targets and Xcode / Android SDK tooling.

---

## License

Copyright © 2026 Timothy Cheatwood. All rights reserved.

No license file is included, so no permission is granted to copy, modify or redistribute this
code. Add a license before publishing if that is the intent.
