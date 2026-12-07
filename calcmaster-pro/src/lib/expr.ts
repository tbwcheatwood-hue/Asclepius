// Expression tokenizer, parser and complex-aware evaluator.
// The evaluator records a step trace so the UI can show intermediate results.

import {
  Cx,
  ZERO,
  abs as cabs,
  acos,
  acosh,
  add,
  arg,
  asin,
  asinh,
  atan,
  atanh,
  conj,
  cos,
  cosh,
  cx,
  div,
  exp,
  ln,
  log10,
  log2,
  mul,
  neg,
  pow,
  sin,
  sinh,
  sqrt,
  sub,
  tan,
  tanh
} from "./complex";
import { erf, factorial, gamma, gcd, lcm, nCr, nPr } from "./special";
import { evaluateHighPrecision, HPUnsupported } from "./decimal";
import { getWorkspace } from "./workspace";
import type { PrecisionMode, UserFunction } from "./workspace";

export type AngleMode = "deg" | "rad" | "grad";

export interface Step {
  text: string;
  value: string;
}

export interface EvalResult {
  ok: boolean;
  input: string;
  value: Cx;
  steps: Step[];
  warnings: string[];
  functions: string[];
  variables: string[];
  error?: string;
  errorAt?: number;
}

export class ExprError extends Error {
  position: number;
  constructor(message: string, position = 0) {
    super(message);
    this.name = "ExprError";
    this.position = position;
  }
}

// ---------------------------------------------------------------------------
// Tokenizer
// ---------------------------------------------------------------------------

type TokenType = "number" | "ident" | "op" | "lparen" | "rparen" | "comma" | "bar";

interface Token {
  type: TokenType;
  value: string;
  start: number;
  end: number;
}

const UNICODE: Record<string, string> = {
  "×": "*",
  "·": "*",
  "⋅": "*",
  "÷": "/",
  "−": "-",
  "–": "-",
  "—": "-",
  "π": "pi",
  "²": "^2",
  "³": "^3",
  "√": "sqrt",
  "∞": "Infinity",
  "％": "%"
};

export function normalize(input: string): string {
  let out = "";
  for (const ch of input) out += UNICODE[ch] ?? ch;
  return out;
}

const isDigit = (c: string) => c >= "0" && c <= "9";
const isAlpha = (c: string) => /[A-Za-z_α-ωΑ-Ω]/.test(c);

function tokenize(src: string): Token[] {
  const tokens: Token[] = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (c === " " || c === "\t" || c === "\n" || c === "\r" || c === "_") {
      i++;
      continue;
    }
    if (isDigit(c) || (c === "." && isDigit(src[i + 1] ?? ""))) {
      const start = i;
      while (i < src.length && isDigit(src[i])) i++;
      if (src[i] === ".") {
        i++;
        while (i < src.length && isDigit(src[i])) i++;
      }
      // Exponent notation: 1e-3, 2.5E6 (only when digits follow, so 2e stays 2·e)
      if ((src[i] === "e" || src[i] === "E")) {
        const next = src[i + 1] ?? "";
        const afterSign = src[i + 2] ?? "";
        if (isDigit(next) || ((next === "+" || next === "-") && isDigit(afterSign))) {
          i += next === "+" || next === "-" ? 2 : 1;
          while (i < src.length && isDigit(src[i])) i++;
        }
      }
      tokens.push({ type: "number", value: src.slice(start, i), start, end: i });
      continue;
    }
    if (isAlpha(c)) {
      const start = i;
      while (i < src.length && (isAlpha(src[i]) || isDigit(src[i]))) i++;
      tokens.push({ type: "ident", value: src.slice(start, i), start, end: i });
      continue;
    }
    if ("+-*/^!%".includes(c)) {
      tokens.push({ type: "op", value: c, start: i, end: i + 1 });
      i++;
      continue;
    }
    if (c === "(") {
      tokens.push({ type: "lparen", value: c, start: i, end: i + 1 });
      i++;
      continue;
    }
    if (c === ")") {
      tokens.push({ type: "rparen", value: c, start: i, end: i + 1 });
      i++;
      continue;
    }
    if (c === ",") {
      tokens.push({ type: "comma", value: c, start: i, end: i + 1 });
      i++;
      continue;
    }
    if (c === "|") {
      tokens.push({ type: "bar", value: c, start: i, end: i + 1 });
      i++;
      continue;
    }
    throw new ExprError(`Unexpected character "${c}"`, i);
  }
  return tokens;
}

// ---------------------------------------------------------------------------
// AST
// ---------------------------------------------------------------------------

export type Node =
  | { kind: "num"; value: Cx; text?: string; start: number; end: number }
  | { kind: "var"; name: string; start: number; end: number }
  | { kind: "unary"; op: string; arg: Node; start: number; end: number }
  | { kind: "postfix"; op: string; arg: Node; start: number; end: number }
  | { kind: "binary"; op: string; left: Node; right: Node; start: number; end: number }
  | { kind: "call"; name: string; args: Node[]; start: number; end: number };

const CONSTANTS: Record<string, number> = {
  pi: Math.PI,
  PI: Math.PI,
  e: Math.E,
  tau: 2 * Math.PI,
  phi: (1 + Math.sqrt(5)) / 2,
  inf: Infinity,
  Infinity: Infinity
};

const ONE_ARG = new Set([
  "sin",
  "cos",
  "tan",
  "asin",
  "acos",
  "atan",
  "sinh",
  "cosh",
  "tanh",
  "asinh",
  "acosh",
  "atanh",
  "ln",
  "log",
  "log10",
  "lg",
  "log2",
  "exp",
  "sqrt",
  "cbrt",
  "abs",
  "arg",
  "conj",
  "re",
  "im",
  "floor",
  "ceil",
  "round",
  "sign",
  "deg",
  "rad",
  "gamma",
  "fact",
  "erf"
]);

const TWO_ARG = new Set([
  "logb",
  "root",
  "mod",
  "gcd",
  "lcm",
  "ncr",
  "nCr",
  "npr",
  "nPr",
  "atan2",
  "hypot"
]);

const VARIADIC = new Set(["min", "max"]);

/** A pathological expression should fail with a message, not a frozen UI. */
const MAX_PARSE_DEPTH = 256;
const MAX_TOKENS = 4000;

export class Parser {
  private tokens: Token[];
  private pos = 0;
  private src: string;
  /** Custom function name → parameter count, from the shared workspace. */
  private userFunctions: Record<string, number>;
  foundFunctions = new Set<string>();
  foundVariables = new Set<string>();

  constructor(src: string, userFunctions: Record<string, number> = {}) {
    this.src = src;
    this.userFunctions = userFunctions;
    this.tokens = tokenize(src);
  }

  private peek(): Token | undefined {
    return this.tokens[this.pos];
  }

  private next(): Token | undefined {
    return this.tokens[this.pos++];
  }

  private expect(type: TokenType): Token {
    const t = this.peek();
    if (!t || t.type !== type) {
      const at = t ? t.start : this.src.length;
      throw new ExprError(`Expected ${type === "rparen" ? ")" : type}`, at);
    }
    this.pos++;
    return t;
  }

  /** Rejects pathological input before any recursion starts. */
  private assertBounded(): void {
    let depth = 0;
    let deepest = 0;
    let insideBars = false;
    for (const token of this.tokens) {
      if (token.type === "lparen") {
        depth += 1;
        deepest = Math.max(deepest, depth);
      } else if (token.type === "rparen") {
        depth = Math.max(0, depth - 1);
      } else if (token.type === "bar") {
        // |x| opens on the first bar and closes on the second.
        if (insideBars) depth = Math.max(0, depth - 1);
        else {
          depth += 1;
          deepest = Math.max(deepest, depth);
        }
        insideBars = !insideBars;
      }
    }
    if (deepest > MAX_PARSE_DEPTH) {
      throw new ExprError(
        `Expression nests too deeply (maximum ${MAX_PARSE_DEPTH} levels).`,
        0
      );
    }
    if (this.tokens.length > MAX_TOKENS) {
      throw new ExprError(
        `Expression is too long: ${this.tokens.length} tokens, the limit is ${MAX_TOKENS}.`,
        0
      );
    }
  }

  parse(): Node {
    if (this.tokens.length === 0) throw new ExprError("Empty expression", 0);
    this.assertBounded();
    const node = this.parseAdditive();
    const rest = this.peek();
    if (rest) throw new ExprError(`Unexpected "${rest.value}"`, rest.start);
    return node;
  }

  private parseAdditive(): Node {
    let left = this.parseMultiplicative();
    for (;;) {
      const t = this.peek();
      if (t && t.type === "op" && (t.value === "+" || t.value === "-")) {
        this.next();
        const right = this.parseMultiplicative();
        left = {
          kind: "binary",
          op: t.value,
          left,
          right,
          start: left.start,
          end: right.end
        };
      } else return left;
    }
  }

  private startsFactor(t: Token | undefined): boolean {
    if (!t) return false;
    return (
      t.type === "number" ||
      t.type === "ident" ||
      t.type === "lparen" ||
      t.type === "bar"
    );
  }

  private parseMultiplicative(): Node {
    let left = this.parseUnary();
    for (;;) {
      const t = this.peek();
      if (t && t.type === "op" && (t.value === "*" || t.value === "/")) {
        this.next();
        const right = this.parseUnary();
        left = {
          kind: "binary",
          op: t.value,
          left,
          right,
          start: left.start,
          end: right.end
        };
        continue;
      }
      // Implicit multiplication: 2π, 3(4+1), 2x, (1+2)(3+4)
      if (this.startsFactor(t)) {
        const right = this.parseUnary();
        left = {
          kind: "binary",
          op: "*",
          left,
          right,
          start: left.start,
          end: right.end
        };
        continue;
      }
      return left;
    }
  }

  private parseUnary(): Node {
    const t = this.peek();
    if (t && t.type === "op" && (t.value === "-" || t.value === "+")) {
      this.next();
      const arg = this.parseUnary();
      if (t.value === "+") return arg;
      return { kind: "unary", op: "-", arg, start: t.start, end: arg.end };
    }
    return this.parsePower();
  }

  private parsePower(): Node {
    const base = this.parsePostfix();
    const t = this.peek();
    if (t && t.type === "op" && t.value === "^") {
      this.next();
      // Right associative, and the exponent may carry its own sign: 2^-3
      const exponent = this.parseUnary();
      return {
        kind: "binary",
        op: "^",
        left: base,
        right: exponent,
        start: base.start,
        end: exponent.end
      };
    }
    return base;
  }

  private parsePostfix(): Node {
    let node = this.parsePrimary();
    for (;;) {
      const t = this.peek();
      if (t && t.type === "op" && (t.value === "!" || t.value === "%")) {
        this.next();
        node = {
          kind: "postfix",
          op: t.value,
          arg: node,
          start: node.start,
          end: t.end
        };
        continue;
      }
      return node;
    }
  }

  private parsePrimary(): Node {
    const t = this.peek();
    if (!t) throw new ExprError("Expression ends unexpectedly", this.src.length);

    if (t.type === "number") {
      this.next();
      const value = Number(t.value);
      if (Number.isNaN(value)) throw new ExprError(`Invalid number "${t.value}"`, t.start);
      return { kind: "num", value: cx(value), text: t.value, start: t.start, end: t.end };
    }

    if (t.type === "ident") {
      this.next();
      const name = t.value;
      const lower = name.toLowerCase();
      if (this.peek()?.type === "lparen") {
        const userArity = this.userFunctions[name];
        if (
          userArity === undefined &&
          !ONE_ARG.has(name) &&
          !TWO_ARG.has(name) &&
          !VARIADIC.has(lower)
        ) {
          throw new ExprError(`Unknown function "${name}"`, t.start);
        }
        const allowsTwo = name === "log";
        this.next();
        const args: Node[] = [];
        if (this.peek()?.type !== "rparen") {
          args.push(this.parseAdditive());
          while (this.peek()?.type === "comma") {
            this.next();
            args.push(this.parseAdditive());
          }
        }
        const close = this.expect("rparen");
        this.foundFunctions.add(name);
        if (userArity !== undefined) {
          if (args.length !== userArity) {
            throw new ExprError(
              `${name} takes ${userArity} argument${userArity === 1 ? "" : "s"}, got ${args.length}`,
              t.start
            );
          }
        } else if (VARIADIC.has(lower)) {
          if (args.length < 1) throw new ExprError(`${name} needs at least one argument`, t.start);
        } else if (allowsTwo && (args.length === 1 || args.length === 2)) {
          // ok: log(x) or log(base, x)
        } else if (TWO_ARG.has(name)) {
          if (args.length !== 2) {
            throw new ExprError(`${name} takes 2 arguments, got ${args.length}`, t.start);
          }
        } else if (args.length !== 1) {
          throw new ExprError(`${name} takes 1 argument, got ${args.length}`, t.start);
        }
        return { kind: "call", name, args, start: t.start, end: close.end };
      }
      const constant = CONSTANTS[name] ?? CONSTANTS[lower];
      if (constant !== undefined) {
        return { kind: "num", value: cx(constant), start: t.start, end: t.end };
      }
      this.foundVariables.add(name);
      return { kind: "var", name, start: t.start, end: t.end };
    }

    if (t.type === "lparen") {
      this.next();
      const inner = this.parseAdditive();
      this.expect("rparen");
      return inner;
    }

    if (t.type === "bar") {
      this.next();
      const inner = this.parseAdditive();
      const close = this.expect("bar");
      return {
        kind: "call",
        name: "abs",
        args: [inner],
        start: t.start,
        end: close.end
      };
    }

    throw new ExprError(`Unexpected "${t.value}"`, t.start);
  }
}

// ---------------------------------------------------------------------------
// Evaluator
// ---------------------------------------------------------------------------

export interface EvalOptions {
  angleMode?: AngleMode;
  vars?: Record<string, number>;
  /** Set false for numeric routines (integration, root finding) to skip the step trace. */
  trace?: boolean;
  /** Overrides the workspace precision for this evaluation. */
  precision?: PrecisionMode;
  /** Extra user functions on top of the shared workspace. */
  functions?: UserFunction[];
  /** Set false to evaluate without the shared symbols (tests, sandboxes). */
  useWorkspace?: boolean;
}

export const toDeg = (x: number) => (x * 180) / Math.PI;
export const toRad = (x: number) => (x * Math.PI) / 180;

/** Converts an angle in the active unit into radians. */
export function angleToRadians(value: number, mode: AngleMode): number {
  if (mode === "deg") return toRad(value);
  if (mode === "grad") return (value * Math.PI) / 200;
  return value;
}

/** Converts a radian value into the active display unit. */
export function radiansToAngle(value: number, mode: AngleMode): number {
  if (mode === "deg") return toDeg(value);
  if (mode === "grad") return (value * 200) / Math.PI;
  return value;
}

function fmtZ(z: Cx): string {
  if (z.im === 0) return String(z.re);
  if (z.re === 0) return `${z.im}i`;
  return `${z.re}${z.im < 0 ? " − " : " + "}${Math.abs(z.im)}i`;
}

class Evaluator {
  value: Cx = ZERO;
  steps: Step[] = [];
  warnings: string[] = [];
  private src: string;
  private angleMode: AngleMode;
  private vars: Record<string, number>;
  private trace: boolean;
  private userFunctions: Map<string, CompiledUserFunction>;
  private callDepth = 0;

  constructor(
    src: string,
    angleMode: AngleMode,
    vars: Record<string, number>,
    trace: boolean,
    userFunctions: Map<string, CompiledUserFunction> = new Map()
  ) {
    this.src = src;
    this.angleMode = angleMode;
    this.vars = vars;
    this.trace = trace;
    this.userFunctions = userFunctions;
  }

  private record(node: Node, value: Cx): Cx {
    if (!this.trace) return value;
    const text = this.src.slice(node.start, node.end).trim();
    if (text.length > 0) {
      this.steps.push({ text, value: fmtZ(value) });
    }
    return value;
  }

  private realTrigInput(z: Cx): Cx {
    if (this.angleMode !== "rad" && z.im === 0) {
      return cx(angleToRadians(z.re, this.angleMode));
    }
    return z;
  }

  private fromRadians(value: number): number {
    return radiansToAngle(value, this.angleMode);
  }

  evaluate(node: Node): Cx {
    switch (node.kind) {
      case "num":
        return node.value;
      case "var": {
        const bound = this.vars[node.name];
        if (bound === undefined) {
          throw new ExprError(`Unknown symbol "${node.name}"`, node.start);
        }
        return cx(bound);
      }
      case "unary": {
        const v = this.evaluate(node.arg);
        return this.record(node, neg(v));
      }
      case "postfix": {
        const v = this.evaluate(node.arg);
        if (node.op === "!") {
          if (v.im !== 0) throw new ExprError("Factorial of a complex number is not supported", node.start);
          if (Number.isInteger(v.re) && v.re < 0) {
            this.warnings.push(
              "Factorial of a negative integer is a pole of the gamma function, so the value is undefined."
            );
          }
          return this.record(node, cx(factorial(v.re)));
        }
        return this.record(node, div(v, cx(100)));
      }
      case "binary":
        return this.binary(node);
      case "call":
        return this.call(node);
      default:
        throw new ExprError("Malformed expression", 0);
    }
  }

  private binary(node: Extract<Node, { kind: "binary" }>): Cx {
    const a = this.evaluate(node.left);
    const b = this.evaluate(node.right);
    let out: Cx;
    switch (node.op) {
      case "+":
        out = add(a, b);
        break;
      case "-":
        out = sub(a, b);
        break;
      case "*":
        out = mul(a, b);
        break;
      case "/":
        if (b.re === 0 && b.im === 0) {
          this.warnings.push(
            "Division by zero: division by 0 is undefined; the limit is unbounded."
          );
          out = cx(a.re / 0, a.im === 0 ? 0 : NaN);
        } else {
          out = div(a, b);
        }
        break;
      case "^":
        out = pow(a, b);
        if (Number.isNaN(out.re) && Number.isNaN(out.im)) {
          this.warnings.push("Undefined power: 0 raised to a non-positive exponent.");
        }
        break;
      default:
        throw new ExprError(`Unsupported operator "${node.op}"`, node.start);
    }
    if (out.im !== 0) {
      this.warnings.push("Complex result: no real number satisfies this expression.");
    }
    return this.record(node, out);
  }

  /** Evaluates f(x) = … with its parameters bound in a temporary scope. */
  private callUserFunction(
    fn: CompiledUserFunction,
    args: Cx[],
    node: Extract<Node, { kind: "call" }>
  ): Cx {
    if (this.callDepth >= MAX_USER_CALL_DEPTH) {
      throw new ExprError(`Recursion limit reached in ${fn.name}(…)`, node.start);
    }
    const bindings: Record<string, number> = {};
    for (let i = 0; i < fn.params.length; i += 1) {
      const arg = args[i] ?? ZERO;
      if (arg.im !== 0) {
        throw new ExprError(`${fn.name} needs real arguments`, node.start);
      }
      bindings[fn.params[i]] = arg.re;
    }
    const saved = this.vars;
    this.vars = { ...saved, ...bindings };
    this.callDepth += 1;
    try {
      return this.evaluate(fn.ast);
    } finally {
      this.callDepth -= 1;
      this.vars = saved;
    }
  }

  private call(node: Extract<Node, { kind: "call" }>): Cx {
    const args = node.args.map((a) => this.evaluate(a));
    const name = node.name;
    const lower = name.toLowerCase();
    let out: Cx;

    const custom = this.userFunctions.get(name);
    if (custom) return this.callUserFunction(custom, args, node);

    const complexCheck = (fn: string, z: Cx) => {
      if (z.im !== 0) {
        this.warnings.push(
          `${fn} of a complex argument uses the principal branch; there are infinitely many values.`
        );
      }
    };

    if (VARIADIC.has(lower)) {
      const reals = args.map((a) => a.re);
      if (args.some((a) => a.im !== 0)) throw new ExprError(`${name} needs real arguments`, node.start);
      out = cx(lower === "min" ? Math.min(...reals) : Math.max(...reals));
      return this.record(node, out);
    }

    // log(base, x) is accepted alongside log(x) = log10(x)
    if (name === "log" && args.length === 2) {
      if (args[0].re <= 0 || args[0].re === 1) {
        throw new ExprError("Logarithm base must be positive and ≠ 1", node.start);
      }
      return this.record(node, div(ln(args[1]), ln(args[0])));
    }

    if (TWO_ARG.has(name)) {
      const [a, b] = args;
      switch (name) {
        case "logb":
          if (a.re <= 0 || a.re === 1) throw new ExprError("Logarithm base must be positive and ≠ 1", node.start);
          out = div(ln(b), ln(a));
          break;
        case "root": {
          // root(n, x) = x^(1/n)
          if (a.re === 0) throw new ExprError("Root index cannot be 0", node.start);
          out = pow(b, cx(1 / a.re));
          if (b.im === 0 && b.re < 0 && Number.isInteger(a.re) && a.re % 2 !== 0) {
            out = cx(-Math.pow(-b.re, 1 / a.re));
          }
          break;
        }
        case "mod": {
          if (b.re === 0) throw new ExprError("Modulo by zero is undefined", node.start);
          out = cx(a.re - b.re * Math.floor(a.re / b.re));
          break;
        }
        case "gcd":
          out = cx(gcd(a.re, b.re));
          break;
        case "lcm":
          out = cx(lcm(a.re, b.re));
          break;
        case "ncr":
        case "nCr":
          out = cx(nCr(a.re, b.re));
          break;
        case "npr":
        case "nPr":
          out = cx(nPr(a.re, b.re));
          break;
        case "atan2": {
          const angle = Math.atan2(a.re, b.re);
          out = cx(this.fromRadians(angle));
          break;
        }
        case "hypot":
          out = cx(Math.hypot(a.re, b.re));
          break;
        default:
          throw new ExprError(`Unknown function "${name}"`, node.start);
      }
      return this.record(node, out);
    }

    const z = args[0];
    switch (name) {
      case "sin":
        out = sin(this.realTrigInput(z));
        break;
      case "cos":
        out = cos(this.realTrigInput(z));
        break;
      case "tan":
        if (z.im === 0) {
          const radians = angleToRadians(z.re, this.angleMode);
          if (Math.abs(Math.cos(radians)) < 1e-15) {
            this.warnings.push("tan is undefined at odd multiples of 90° (a vertical asymptote).");
          }
        }
        out = tan(this.realTrigInput(z));
        break;
      case "asin": {
        out = asin(z);
        complexCheck(name, z);
        if (this.angleMode !== "rad" && out.im === 0) out = cx(this.fromRadians(out.re));
        break;
      }
      case "acos": {
        out = acos(z);
        complexCheck(name, z);
        if (this.angleMode !== "rad" && out.im === 0) out = cx(this.fromRadians(out.re));
        break;
      }
      case "atan": {
        out = atan(z);
        complexCheck(name, z);
        if (this.angleMode !== "rad" && out.im === 0) out = cx(this.fromRadians(out.re));
        break;
      }
      case "sinh":
        out = sinh(z);
        break;
      case "cosh":
        out = cosh(z);
        break;
      case "tanh":
        out = tanh(z);
        break;
      case "asinh":
        out = asinh(z);
        break;
      case "acosh":
        out = acosh(z);
        complexCheck(name, z);
        break;
      case "atanh":
        out = atanh(z);
        complexCheck(name, z);
        break;
      case "ln":
        if (z.re === 0 && z.im === 0) {
          this.warnings.push("ln(0) is undefined (−∞ as a limit).");
        }
        if (z.im === 0 && z.re < 0) {
          this.warnings.push("ln of a negative number is not real; showing the principal complex value.");
        }
        out = ln(z);
        break;
      case "log":
      case "log10":
      case "lg":
        if (z.re === 0 && z.im === 0) this.warnings.push("log(0) is undefined (−∞ as a limit).");
        if (z.im === 0 && z.re < 0) {
          this.warnings.push("log of a negative number is not real; showing the principal complex value.");
        }
        out = log10(z);
        break;
      case "log2":
        out = log2(z);
        break;
      case "exp":
        out = exp(z);
        break;
      case "sqrt":
        if (z.im === 0 && z.re < 0) {
          this.warnings.push("√ of a negative number is not real; showing the complex root.");
        }
        out = sqrt(z);
        break;
      case "cbrt":
        out = z.im === 0 && z.re < 0 ? cx(-Math.cbrt(-z.re)) : pow(z, cx(1 / 3));
        break;
      case "abs":
        out = cx(cabs(z));
        break;
      case "arg": {
        const a = arg(z);
        out = cx(this.fromRadians(a));
        break;
      }
      case "conj":
        out = conj(z);
        break;
      case "re":
        out = cx(z.re);
        break;
      case "im":
        out = cx(z.im);
        break;
      case "floor":
        out = cx(Math.floor(z.re));
        break;
      case "ceil":
        out = cx(Math.ceil(z.re));
        break;
      case "round":
        out = cx(Math.round(z.re));
        break;
      case "sign":
        out = cx(Math.sign(z.re));
        break;
      case "deg":
        out = cx(toDeg(z.re));
        break;
      case "rad":
        out = cx(toRad(z.re));
        break;
      case "gamma":
        if (z.im !== 0) {
          throw new ExprError("gamma is only defined for real arguments here", node.start);
        }
        out = cx(gamma(z.re));
        break;
      case "fact":
        out = cx(factorial(z.re));
        break;
      case "erf":
        out = cx(erf(z.re));
        break;
      default:
        throw new ExprError(`Unknown function "${name}"`, node.start);
    }
    return this.record(node, out);
  }
}

// gamma and erf live in ./special, which uses the Lanczos series and a
// continued fraction (≈1e-15) rather than the A&S approximation that used to be
// duplicated here (≈1e-7, so erf(1) disagreed with itself across panels).

export interface CompiledUserFunction {
  name: string;
  params: string[];
  ast: Node;
}

/** A self-recursive definition is an error the user can see, not a hang. */
const MAX_USER_CALL_DEPTH = 64;

/**
 * Parses every custom function body once. Bodies that do not parse are 
 * reported to the caller instead of being dropped silently.
 */
export function compileUserFunctions(functions: UserFunction[]): {
  table: Map<string, CompiledUserFunction>;
  errors: string[];
} {
  const arities: Record<string, number> = {};
  for (const fn of functions) arities[fn.name] = fn.params.length;
  const table = new Map<string, CompiledUserFunction>();
  const errors: string[] = [];
  for (const fn of functions) {
    try {
      const ast = new Parser(fn.body, arities).parse();
      table.set(fn.name, { name: fn.name, params: fn.params, ast });
    } catch (error) {
      errors.push(
        `${fn.name}(${fn.params.join(", ")}): ${error instanceof Error ? error.message : "the body is not valid"}`
      );
    }
  }
  return { table, errors };
}

export function evaluate(
  input: string,
  options: EvalOptions = {}
): EvalResult {
  const workspace = options.useWorkspace === false ? null : getWorkspace();
  const angleMode = options.angleMode ?? workspace?.angleMode ?? "rad";
  const precision = options.precision ?? workspace?.precision ?? "f64";
  const vars = { ...(workspace?.variables ?? {}), ...(options.vars ?? {}) };
  const functions = options.functions ?? workspace?.functions ?? [];
  const normalised = normalize(input);
  const arities: Record<string, number> = {};
  for (const fn of functions) arities[fn.name] = fn.params.length;
  const parser = new Parser(normalised, arities);
  const result: EvalResult = {
    ok: false,
    input,
    value: ZERO,
    steps: [],
    warnings: [],
    functions: [],
    variables: []
  };
  const compiledFns = compileUserFunctions(functions);
  try {
    const ast = parser.parse();
    let exact: number | null = null;
    if (precision === "high") {
      try {
        const high = evaluateHighPrecision(ast, {
          vars,
          angleMode,
          functions: compiledFns.table
        });
        exact = high.value;
        result.warnings.push(...high.warnings);
      } catch (error) {
        if (!(error instanceof HPUnsupported)) throw error;
        result.warnings.push(
          `High-precision mode could not evaluate this expression (${error.message}); using binary64.`
        );
      }
    }
    const evaluator = new Evaluator(normalised, angleMode, vars, options.trace !== false, compiledFns.table);
    const value = evaluator.evaluate(ast);
    const dust = 1e-12 * Math.max(1, cabs(value));
    result.value = {
      re: Math.abs(value.re) < dust && !Number.isInteger(value.re) ? 0 : value.re,
      im: Math.abs(value.im) < dust ? 0 : value.im
    };
    if (exact !== null) {
      result.value = { re: exact, im: 0 };
    }
    result.steps = evaluator.steps;
    result.warnings = dedupe([...result.warnings, ...evaluator.warnings, ...compiledFns.errors]);
    result.functions = [...parser.foundFunctions].sort();
    result.variables = [...parser.foundVariables].sort();
    result.ok = !Number.isNaN(result.value.re) || !Number.isNaN(result.value.im);
    if (!result.ok) {
      result.error = "The expression is undefined for these inputs.";
    }
    return result;
  } catch (err) {
    if (err instanceof ExprError) {
      result.error = err.message;
      result.errorAt = err.position;
    } else {
      result.error = err instanceof Error ? err.message : "Could not evaluate the expression.";
    }
    return result;
  }
}

/**
 * Compiles an expression once and returns a fast evaluator — used by graphing
 * and numerical routines that evaluate thousands of times.
 */
export function compile(
  input: string,
  angleMode: AngleMode = "rad",
  symbols?: { variables?: Record<string, number>; functions?: UserFunction[] }
): (vars: Record<string, number>) => Cx {
  const workspace = symbols ? null : getWorkspace();
  const variables = symbols?.variables ?? workspace?.variables ?? {};
  const functions = symbols?.functions ?? workspace?.functions ?? [];
  const normalised = normalize(input);
  const arities: Record<string, number> = {};
  for (const fn of functions) arities[fn.name] = fn.params.length;
  const parser = new Parser(normalised, arities);
  const ast = parser.parse();
  const compiledFns = compileUserFunctions(functions);
  return (vars: Record<string, number>): Cx => {
    const evaluator = new Evaluator(
      normalised,
      angleMode,
      { ...variables, ...vars },
      false,
      compiledFns.table
    );
    try {
      return evaluator.evaluate(ast);
    } catch {
      // Undefined points are gaps in the curve; the caller samples thousands.
      return { re: NaN, im: NaN };
    }
  };
}

function dedupe(items: string[]): string[] {
  return [...new Set(items)];
}


