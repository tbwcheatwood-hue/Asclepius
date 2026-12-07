# CalcMaster Pro

A scientific calculator workbench for the desktop, built with Tauri 2 (Rust host, system
webview) and React. Everything is computed locally: no account, no network calls, no
telemetry.

## What it does

| Section | Capabilities |
| --- | --- |
| **Calculator** | Full expression parser with implicit multiplication (`2π`, `3(4+1)`), powers, factorials, percentages, `ans`, constants (`pi`, `e`, `tau`, `phi`), and complex-aware functions. Shows a step trace, decimal / scientific / fraction / exact-constant forms, and warns about division by zero, complex branches and gamma poles. |
| **Graphing** | `y = f(x)` layers, parametric `x(t), y(t)`, polar `r(θ)`, implicit `F(x, y) = c` contours (marching squares), and CSV scatter data. Layers overlay with distinct colours. Drag to pan, wheel to zoom, auto-scaled ticks, derivative/integral overlay curves, intersection detection (`f(x) = g(x)` by bisection), and animation of parametric/polar curves. Export PNG (2×), SVG and PDF. |
| **3D Surface** | `z = f(x, y)` sampled on an adjustable mesh, perspective projection, painter's-algorithm depth sorting, Lambert shading and a height colour ramp. Drag to rotate, wheel to zoom, wireframe toggle, and PNG/SVG/PDF export of the projected mesh. |
| **Calculus** | Numerical derivative and partial derivative (Richardson-extrapolated central differences), adaptive Simpson integration with a trapezoid cross-check, two-sided limit probing, Taylor coefficients, and Newton–Raphson root finding. |
| **Matrices** | Two editable matrices (2×2–4×4): addition, subtraction, multiplication, determinant (LU), inverse (Gauss–Jordan), transpose, rank, trace, and eigenvalues/eigenvectors via the characteristic polynomial (interpolation) solved with Durand–Kerner in complex arithmetic. |
| **Statistics** | Descriptive statistics (mean, median, mode, quartiles, IQR, sample/population variance and standard deviation, skewness, CV), histogram, two-tailed one-sample t-test with p-value, normal pdf/cdf, and the binomial distribution. |
| **Complex** | Rectangular and polar arithmetic on two operands, modulus/argument/conjugate, and nth roots. |
| **Units** | Twelve categories (length, mass, time, temperature, area, volume, speed, energy, power, pressure, angle, data) with base-unit factors, affine offsets for temperature, and dimensional labels. |
| **Logic & Sets** | Truth tables for Boolean expressions (up to 6 variables, tautology/contradiction/contingent classification) and set union, intersection, difference, symmetric difference, subset tests and product size. |

## Requirements

- Node.js 20 or newer
- Rust 1.77+ with the usual Tauri system dependencies
  - Linux: `libwebkit2gtk-4.1-dev`, `libgtk-3-dev`, `librsvg2-dev`, `build-essential`
  - Windows: WebView2 (installed with the app) and MSVC build tools
  - macOS: Xcode command line tools

## Run it

```bash
npm install

# Browser preview (fastest way to look at the UI)
npm run dev            # http://127.0.0.1:1420

# Native desktop window with hot reload
npm run desktop        # tauri dev

# Installers for the current platform
npm run desktop:build  # tauri build
```

`npm run desktop:build` produces the platform's bundle: AppImage and `.deb` on Linux,
`.msi`/NSIS `.exe` on Windows, `.app`/`.dmg` on macOS. Each platform must be built on
that platform (or with Tauri's CI action) because the webview is a system component.

## Using the app

- **Enter** evaluates, **Esc** clears the expression. Implicit multiplication is accepted.
- The `DEG` / `RAD` switch in the header drives trigonometric functions everywhere,
  including the graph and calculus panels.
- **Graphing:** drag the canvas to pan, wheel to zoom around the cursor, double-click to
  reset. Layer colours are editable per layer. Function layers can overlay `d/dx` or
  `∫ f(x) dx` as dashed curves. Intersections between visible function layers are listed
  below the canvas.
- **3D:** drag to orbit, wheel to zoom, double-click to reset the camera.
- **Exports:** PNG renders at 2× device resolution, SVG is vector, PDF embeds the 2×
  rendering on a single page. In the Tauri build a native save dialog chooses the path;
  in the browser preview the file downloads normally.

## How it is built

```
src/
  lib/
    complex.ts    complex arithmetic (principal branches)
    special.ts    gamma, factorials, erf, incomplete beta, t/normal distributions
    expr.ts       tokenizer → Pratt-style parser → complex evaluator with step trace
    format.ts     decimal / scientific / fraction / polar rendering
    exact.ts      continued-fraction rationals and closed-form recognition
    calculus.ts   derivatives, adaptive Simpson, limits, Taylor, Newton roots
    matrix.ts     LU, Gauss–Jordan, RREF, characteristic polynomial, Durand–Kerner
    stats.ts      descriptives, t-test, normal/binomial
    units.ts      unit table with dimensions and affine scales
    logic.ts      Boolean parser with truth tables, set operations
    graph2d.ts    sampling, ticks, scene, canvas + SVG renderers, intersections
    graph3d.ts    surface mesh, camera, shading, SVG serialisation
    pdf.ts        minimal single-page PDF writer (JPEG XObject)
    save.ts       native save dialog in Tauri, download fallback in browsers
  components/     one panel per section plus shared primitives
  App.tsx         navigation, settings and history persistence
src-tauri/        Tauri 2 host: window config, save command, icons
```

The graph scene is plain data (paths, ticks, labels), so the canvas renderer, the SVG
export and the PDF export draw exactly the same geometry. The 3D scene stores projected,
depth-sorted polygons for the same reason.

## Precision and limits

- All arithmetic is IEEE-754 binary64 (about 15–16 significant digits). Values near 10⁻¹⁶
  are rounding noise; results that rely on heavy cancellation lose accuracy.
- Calculus, roots and Taylor coefficients are **numerical**: they use finite differences
  and quadrature, not symbolic algebra. Discontinuous or singular integrands may need a
  split interval.
- Implicit contours are marching-squares approximations on a fixed grid; zooming in
  refines them up to the grid resolution.
- Statistics use the sample formulas shown in the UI; the t-test assumes approximately
  normal data.
- Nothing here replaces engineering, medical or financial verification.

## Checks

```bash
npm run typecheck   # strict TypeScript
npm run build       # typecheck + production bundle
```

The numeric layer was additionally exercised against known values (trigonometric
identities, logarithms, gamma, erf, statistical moments, determinants, eigenvalues,
unit conversions, truth tables, derivatives/integrals/limits, contour and surface
sampling).
