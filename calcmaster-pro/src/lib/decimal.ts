// High-precision evaluation path.
//
// When the workspace precision mode is "high", real-valued expressions are
// evaluated with decimal.js at 40 significant digits, so 0.1 + 0.2 produces
// 0.3 instead of 0.30000000000000004. Anything the decimal path cannot do
// (complex branches, gamma, user functions) raises HPUnsupported and the caller
// falls back to the binary64 evaluator, so no result is ever invented.

import Decimal from "decimal.js";
import type { AngleMode, CompiledUserFunction, Node } from "./expr";

Decimal.set({ precision: 40, rounding: Decimal.ROUND_HALF_EVEN });

/** Signals that this expression needs the binary64 evaluator instead. */
export class HPUnsupported extends Error {
  constructor(reason: string) {
    super(reason);
    this.name = "HPUnsupported";
  }
}

export interface HighPrecisionOptions {
  vars: Record<string, number>;
  angleMode: AngleMode;
  functions?: Map<string, CompiledUserFunction>;
}

const PI = Decimal.acos(-1);
const RAD_PER_DEG = PI.div(180);
const RAD_PER_GRAD = PI.div(200);

type D = Decimal;

function toRadians(value: D, mode: AngleMode): D {
  if (mode === "deg") return value.mul(RAD_PER_DEG);
  if (mode === "grad") return value.mul(RAD_PER_GRAD);
  return value;
}

function fromRadians(value: D, mode: AngleMode): D {
  if (mode === "deg") return value.div(RAD_PER_DEG);
  if (mode === "grad") return value.div(RAD_PER_GRAD);
  return value;
}

function requireFinite(value: D): D {
  if (!value.isFinite()) throw new HPUnsupported("the result is not finite");
  return value;
}

function integerOf(value: D): number {
  if (!value.isInteger()) throw new HPUnsupported("expected an integer argument");
  const asNumber = value.toNumber();
  if (!Number.isSafeInteger(asNumber)) throw new HPUnsupported("integer argument is too large");
  return asNumber;
}

function factorial(n: number): Decimal {
  if (n < 0 || n > 10000) throw new HPUnsupported("factorial is out of the supported range");
  let acc = new Decimal(1);
  for (let i = 2; i <= n; i++) acc = acc.mul(i);
  return acc;
}

function combination(n: number, r: number): Decimal {
  if (r < 0 || n < 0 || r > n) return new Decimal(0);
  const k = Math.min(r, n - r);
  let acc = new Decimal(1);
  for (let i = 0; i < k; i++) acc = acc.mul(n - i).div(i + 1);
  return acc;
}

function gcdDecimal(a: number, b: number): Decimal {
  let x = Math.abs(a);
  let y = Math.abs(b);
  while (y) {
    const t = x % y;
    x = y;
    y = t;
  }
  return new Decimal(x);
}

function evalNode(node: Node, opts: HighPrecisionOptions): D {
  switch (node.kind) {
    case "num": {
      if (node.text) {
        try {
          return new Decimal(node.text);
        } catch {
          throw new HPUnsupported(`cannot read the number ${node.text}`);
        }
      }
      return new Decimal(node.value.re);
    }
    case "var": {
      const bound = opts.vars[node.name];
      if (bound === undefined) throw new HPUnsupported(`unknown symbol ${node.name}`);
      return new Decimal(bound);
    }
    case "unary":
      return evalNode(node.arg, opts).neg();
    case "postfix": {
      const value = evalNode(node.arg, opts);
      if (node.op === "!") return factorial(integerOf(value));
      return value.div(100);
    }
    case "binary": {
      const left = evalNode(node.left, opts);
      const right = evalNode(node.right, opts);
      switch (node.op) {
        case "+":
          return left.add(right);
        case "-":
          return left.sub(right);
        case "*":
          return left.mul(right);
        case "/":
          if (right.isZero()) throw new HPUnsupported("division by zero");
          return left.div(right);
        case "^": {
          if (left.isNegative() && !right.isInteger()) {
            throw new HPUnsupported("a negative base with a fractional exponent is complex");
          }
          return requireFinite(left.pow(right));
        }
        default:
          throw new HPUnsupported(`operator ${node.op}`);
      }
    }
    case "call":
      return evalCall(node, opts);
    default:
      throw new HPUnsupported("unsupported syntax");
  }
}

function evalCall(node: Extract<Node, { kind: "call" }>, opts: HighPrecisionOptions): D {
  const args = node.args.map((arg) => evalNode(arg, opts));
  const [a, b] = args;
  switch (node.name) {
    case "sin":
      return toRadians(a, opts.angleMode).sin();
    case "cos":
      return toRadians(a, opts.angleMode).cos();
    case "tan":
      return toRadians(a, opts.angleMode).tan();
    case "asin":
      return fromRadians(requireFinite(a.asin()), opts.angleMode);
    case "acos":
      return fromRadians(requireFinite(a.acos()), opts.angleMode);
    case "atan":
      return fromRadians(a.atan(), opts.angleMode);
    case "sinh":
      return a.sinh();
    case "cosh":
      return a.cosh();
    case "tanh":
      return a.tanh();
    case "asinh":
      return a.asinh();
    case "acosh":
      return requireFinite(a.acosh());
    case "atanh":
      return requireFinite(a.atanh());
    case "ln":
    case "log":
      return requireFinite(a.ln());
    case "log10":
    case "lg":
      return requireFinite(a.log(10));
    case "log2":
      return requireFinite(a.log(2));
    case "exp":
      return requireFinite(a.exp());
    case "sqrt":
      if (a.isNegative()) throw new HPUnsupported("the square root of a negative number is complex");
      return a.sqrt();
    case "cbrt":
      return a.cbrt();
    case "abs":
      return a.abs();
    case "floor":
      return a.floor();
    case "ceil":
      return a.ceil();
    case "round":
      return a.toDecimalPlaces(0, Decimal.ROUND_HALF_UP);
    case "sign":
      return new Decimal(a.isZero() ? 0 : a.isNegative() ? -1 : 1);
    case "deg":
      return fromRadians(a, "deg");
    case "rad":
      return toRadians(a, "deg");
    case "fact":
      return factorial(integerOf(a));
    case "ncr":
    case "nCr":
      return combination(integerOf(a), integerOf(b));
    case "npr":
    case "nPr": {
      const n = integerOf(a);
      const r = integerOf(b);
      if (r < 0 || n < 0 || r > n) return new Decimal(0);
      let acc = new Decimal(1);
      for (let i = 0; i < r; i++) acc = acc.mul(n - i);
      return acc;
    }
    case "gcd":
      return gcdDecimal(integerOf(a), integerOf(b));
    case "lcm": {
      const g = gcdDecimal(integerOf(a), integerOf(b));
      if (g.isZero()) return new Decimal(0);
      return a.abs().mul(b.abs()).div(g);
    }
    case "mod":
      if (b.isZero()) throw new HPUnsupported("modulo by zero");
      return a.mod(b);
    case "root": {
      const index = integerOf(a);
      if (index === 0) throw new HPUnsupported("root index 0");
      if (b.isNegative() && index % 2 === 0) {
        throw new HPUnsupported("an even root of a negative number is complex");
      }
      return b.pow(new Decimal(1).div(index));
    }
    case "logb":
      if (a.lte(0) || a.eq(1)) throw new HPUnsupported("invalid logarithm base");
      return requireFinite(b.ln().div(a.ln()));
    case "atan2":
      return fromRadians(Decimal.atan2(a, b), opts.angleMode);
    case "hypot":
      return a.mul(a).add(b.mul(b)).sqrt();
    case "min":
      return Decimal.min(...args);
    case "max":
      return Decimal.max(...args);
    default:
      throw new HPUnsupported(`function ${node.name} has no decimal implementation`);
  }
}

/** Evaluates a parsed real expression at 40 digits. Throws HPUnsupported. */
export function evaluateHighPrecision(
  ast: Node,
  options: HighPrecisionOptions
): { value: number; warnings: string[] } {
  const value = evalNode(ast, options);
  requireFinite(value);
  const asNumber = value.toNumber();
  if (!Number.isFinite(asNumber)) throw new HPUnsupported("the result is outside the f64 range");
  const warnings = [
    "High-precision mode: evaluated with 40 significant decimal digits; the displayed value is the nearest binary64."
  ];
  return { value: asNumber, warnings };
}

export const HIGH_PRECISION_DIGITS = 40;

/** Exposed for tests: exact decimal text of an arithmetic expression. */
export function decimalText(ast: Node, options: HighPrecisionOptions): string {
  return evalNode(ast, options).toString();
}
