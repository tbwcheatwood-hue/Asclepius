// Best-effort conversion of calculator source text into LaTeX for display.
//
// This module is deliberately independent of the evaluator: it has to render
// half-typed input (a trailing "(" or "+"), so it never throws and never
// refuses. Anything the tokenizer cannot read is the only case that falls back
// to a literal \text{...} block, and that fallback is visible to the user rather
// than silently empty.

const GREEK: Record<string, string> = {
  alpha: "\\alpha",
  beta: "\\beta",
  gamma: "\\gamma",
  delta: "\\delta",
  epsilon: "\\epsilon",
  varepsilon: "\\varepsilon",
  zeta: "\\zeta",
  eta: "\\eta",
  theta: "\\theta",
  vartheta: "\\vartheta",
  iota: "\\iota",
  kappa: "\\kappa",
  lambda: "\\lambda",
  mu: "\\mu",
  nu: "\\nu",
  xi: "\\xi",
  pi: "\\pi",
  rho: "\\rho",
  sigma: "\\sigma",
  tau: "\\tau",
  upsilon: "\\upsilon",
  phi: "\\phi",
  varphi: "\\varphi",
  chi: "\\chi",
  psi: "\\psi",
  omega: "\\omega",
  Gamma: "\\Gamma",
  Delta: "\\Delta",
  Theta: "\\Theta",
  Lambda: "\\Lambda",
  Xi: "\\Xi",
  Pi: "\\Pi",
  Sigma: "\\Sigma",
  Upsilon: "\\Upsilon",
  Phi: "\\Phi",
  Psi: "\\Psi",
  Omega: "\\Omega"
};

const CONSTANTS: Record<string, string> = {
  e: "e",
  i: "i",
  inf: "\\infty",
  infinity: "\\infty",
  ans: "\\mathrm{ans}",
  phi: "\\varphi"
};

const OPERATOR_FUNCTIONS: Record<string, string> = {
  sin: "\\sin",
  cos: "\\cos",
  tan: "\\tan",
  sec: "\\sec",
  csc: "\\csc",
  cot: "\\cot",
  sinh: "\\sinh",
  cosh: "\\cosh",
  tanh: "\\tanh",
  asin: "\\arcsin",
  acos: "\\arccos",
  atan: "\\arctan",
  asinh: "\\operatorname{arcsinh}",
  acosh: "\\operatorname{arccosh}",
  atanh: "\\operatorname{arctanh}",
  ln: "\\ln",
  exp: "\\exp",
  min: "\\min",
  max: "\\max",
  round: "\\operatorname{round}",
  sign: "\\operatorname{sgn}",
  gamma: "\\Gamma",
  erf: "\\operatorname{erf}",
  arg: "\\arg",
  re: "\\operatorname{Re}",
  im: "\\operatorname{Im}",
  deg: "\\operatorname{deg}",
  rad: "\\operatorname{rad}",
  atan2: "\\operatorname{atan2}",
  hypot: "\\operatorname{hypot}"
};

const LOG_FUNCTIONS: Record<string, string> = {
  log: "\\log",
  lg: "\\log_{10}",
  log10: "\\log_{10}",
  log2: "\\log_{2}"
};

const COMPARISONS: Record<string, string> = {
  "=": "=",
  "<": "\\lt",
  ">": "\\gt",
  "<=": "\\le",
  ">=": "\\ge",
  "!=": "\\ne"
};

const UNICODE: Record<string, string> = {
  "×": "*",
  "·": "*",
  "⋅": "*",
  "÷": "/",
  "−": "-",
  "–": "-",
  "—": "-",
  "π": "pi",
  "θ": "theta",
  "√": "sqrt",
  "≤": "<=",
  "≥": ">=",
  "≠": "!=",
  "∞": "infinity",
  "²": "^2",
  "³": "^3",
  "％": "%"
};

type TokenType = "num" | "ident" | "op" | "lparen" | "rparen" | "bar" | "comma" | "compare";

interface Token {
  type: TokenType;
  value: string;
}

interface LatexNode {
  tex: string;
  /** A single symbol or a parenthesised group, safe as a power base. */
  atomic: boolean;
}

/** Escapes text so it can sit inside \text{...} without breaking the formula. */
export function escapeLatexText(text: string): string {
  const special: Record<string, string> = {
    "\\": "\\textbackslash{}",
    "{": "\\{",
    "}": "\\}",
    "%": "\\%",
    "$": "\\$",
    "#": "\\#",
    "&": "\\&",
    "_": "\\_",
    "~": "\\textasciitilde{}",
    "^": "\\textasciicircum{}"
  };
  let out = "";
  for (const char of text) {
    if (char === "\n" || char === "\r" || char === "\t") {
      out += " ";
      continue;
    }
    out += special[char] ?? char;
  }
  return out;
}

function normalize(text: string): string {
  let out = "";
  for (const char of text) out += UNICODE[char] ?? char;
  return out;
}

function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  const isDigit = (char: string) => char >= "0" && char <= "9";
  const isLetter = (char: string) => /[A-Za-z_α-ωΑ-Ω]/.test(char);

  while (index < source.length) {
    const char = source[index];
    if (char === " " || char === "\t" || char === "\n" || char === "\r") {
      index += 1;
      continue;
    }
    if (isDigit(char) || (char === "." && isDigit(source[index + 1] ?? ""))) {
      const start = index;
      while (index < source.length && isDigit(source[index])) index += 1;
      if (source[index] === ".") {
        index += 1;
        while (index < source.length && isDigit(source[index])) index += 1;
      }
      if (source[index] === "e" || source[index] === "E") {
        const next = source[index + 1] ?? "";
        const afterSign = source[index + 2] ?? "";
        if (isDigit(next) || ((next === "+" || next === "-") && isDigit(afterSign))) {
          index += next === "+" || next === "-" ? 2 : 1;
          while (index < source.length && isDigit(source[index])) index += 1;
        }
      }
      tokens.push({ type: "num", value: source.slice(start, index) });
      continue;
    }
    if (isLetter(char)) {
      const start = index;
      while (index < source.length && (isLetter(source[index]) || isDigit(source[index]))) index += 1;
      tokens.push({ type: "ident", value: source.slice(start, index) });
      continue;
    }
    const pair = source.slice(index, index + 2);
    if (pair === "<=" || pair === ">=" || pair === "!=") {
      tokens.push({ type: "compare", value: pair });
      index += 2;
      continue;
    }
    if (char === "=" || char === "<" || char === ">") {
      tokens.push({ type: "compare", value: char });
      index += 1;
      continue;
    }
    if ("+-*/^!%".includes(char)) {
      tokens.push({ type: "op", value: char });
      index += 1;
      continue;
    }
    if (char === "(") {
      tokens.push({ type: "lparen", value: char });
      index += 1;
      continue;
    }
    if (char === ")") {
      tokens.push({ type: "rparen", value: char });
      index += 1;
      continue;
    }
    if (char === ",") {
      tokens.push({ type: "comma", value: char });
      index += 1;
      continue;
    }
    if (char === "|") {
      tokens.push({ type: "bar", value: char });
      index += 1;
      continue;
    }
    throw new Error(`Cannot typeset "${char}"`);
  }
  return tokens;
}

function formatNumber(text: string): string {
  if (/[eE]/.test(text)) {
    const [mantissa, exponent] = text.split(/[eE]/);
    return `${mantissa} \\times 10^{${Number(exponent)}}`;
  }
  return text;
}

function symbol(name: string): string {
  if (name in CONSTANTS) return CONSTANTS[name];
  if (name in GREEK) return GREEK[name];
  if (name.includes("_")) {
    const [head, ...rest] = name.split("_");
    const base = head.length === 1 ? head : `\\mathrm{${escapeLatexText(head)}}`;
    return `${base}_{${escapeLatexText(rest.join("_"))}}`;
  }
  if (name.length === 1) return name;
  return `\\mathrm{${escapeLatexText(name)}}`;
}

function applyFunction(name: string, args: string[]): string {
  const lower = name.toLowerCase();
  const list = args.join(",\\;");
  const wrapped = `\\left(${list}\\right)`;

  switch (lower) {
    case "sqrt":
      return args[0] === undefined ? "\\sqrt{}" : `\\sqrt{${args[0]}}`;
    case "cbrt":
      return args[0] === undefined ? "\\sqrt[3]{}" : `\\sqrt[3]{${args[0]}}`;
    case "abs":
      return `\\left|${args[0] ?? ""}\\right|`;
    case "conj":
      return `\\overline{${args[0] ?? ""}}`;
    case "floor":
      return `\\left\\lfloor ${args[0] ?? ""} \\right\\rfloor`;
    case "ceil":
      return `\\left\\lceil ${args[0] ?? ""} \\right\\rceil`;
    case "root":
      return `\\sqrt[${args[0] ?? ""}]{${args[1] ?? ""}}`;
    case "logb":
      return `\\log_{${args[0] ?? ""}}${args[1] === undefined ? "()" : `\\left(${args[1]}\\right)`}`;
    case "ncr":
      return `\\binom{${args[0] ?? ""}}{${args[1] ?? ""}}`;
    case "npr":
      return `{}_{${args[0] ?? ""}}P_{${args[1] ?? ""}}`;
    case "fact":
      return `${args[0] ?? ""}!`;
    case "log":
      if (args.length >= 2) return `\\log_{${args[0]}}\\left(${args[1]}\\right)`;
      return `\\log${wrapped}`;
    default: {
      const log = LOG_FUNCTIONS[lower];
      if (log) return `${log}${wrapped}`;
      const operator = OPERATOR_FUNCTIONS[lower];
      if (operator) return `${operator}${wrapped}`;
      return `\\operatorname{${escapeLatexText(name)}}${wrapped}`;
    }
  }
}

class LatexParser {
  private tokens: Token[];
  private index = 0;
  /** Nesting depth inside |…|, so the closing bar is not read as a new factor. */
  private barDepth = 0;

  constructor(tokens: Token[]) {
    this.tokens = tokens;
  }

  parse(): string {
    return this.expression().tex;
  }

  private peek(offset = 0): Token | undefined {
    return this.tokens[this.index + offset];
  }

  private next(): Token | undefined {
    return this.tokens[this.index++];
  }

  private startsFactor(token: Token | undefined): boolean {
    if (!token) return false;
    if (token.type === "bar") return this.barDepth === 0;
    return token.type === "num" || token.type === "ident" || token.type === "lparen";
  }

  private expression(): LatexNode {
    let left = this.term();
    for (;;) {
      const token = this.peek();
      if (!token || token.type !== "op" || (token.value !== "+" && token.value !== "-")) return left;
      const before = this.index;
      this.next();
      const right = this.term();
      if (this.index === before) return left;
      left = { tex: `${left.tex} ${token.value} ${right.tex}`, atomic: false };
    }
  }

  private term(): LatexNode {
    let left = this.unary();
    for (;;) {
      const token = this.peek();
      const before = this.index;
      if (token?.type === "op" && token.value === "*") {
        this.next();
        const right = this.unary();
        left = { tex: `${left.tex} \\cdot ${right.tex}`, atomic: false };
      } else if (token?.type === "op" && token.value === "/") {
        this.next();
        const right = this.unary();
        left = { tex: `\\frac{${left.tex}}{${right.tex}}`, atomic: false };
      } else if (this.startsFactor(token)) {
        // Implicit multiplication (2x, 3(4+1), 2\sin x) is juxtaposition in
        // LaTeX, with a thin space when digits and a command would collide.
        const right = this.unary();
        const glue = /^[0-9]$/.test(left.tex.slice(-1)) && /^[0-9]/.test(right.tex) ? "\\," : "";
        left = { tex: `${left.tex}${glue}${right.tex}`, atomic: false };
      } else {
        return left;
      }
      if (this.index === before) return left;
    }
  }

  private unary(): LatexNode {
    const token = this.peek();
    if (token?.type === "op" && (token.value === "-" || token.value === "+")) {
      this.next();
      const arg = this.unary();
      return { tex: `${token.value}${arg.tex}`, atomic: false };
    }
    return this.power();
  }

  private power(): LatexNode {
    const base = this.postfix();
    const token = this.peek();
    if (token?.type === "op" && token.value === "^") {
      this.next();
      const exponent = this.unary();
      const baseTex = base.atomic ? base.tex : `{${base.tex}}`;
      return { tex: `${baseTex}^{${exponent.tex}}`, atomic: true };
    }
    return base;
  }

  private postfix(): LatexNode {
    let node = this.primary();
    for (;;) {
      const token = this.peek();
      if (!token) return node;
      if (token.type === "op" && token.value === "!") {
        this.next();
        node = { tex: `${node.tex}!`, atomic: true };
        continue;
      }
      if (token.type === "op" && token.value === "%") {
        this.next();
        node = { tex: `${node.tex}\\%`, atomic: true };
        continue;
      }
      return node;
    }
  }

  private primary(): LatexNode {
    const token = this.next();
    if (!token) return { tex: "", atomic: true };
    switch (token.type) {
      case "num":
        return { tex: formatNumber(token.value), atomic: true };
      case "ident":
        return this.identifier(token.value);
      case "lparen": {
        const inner = this.expression();
        if (this.peek()?.type === "rparen") this.next();
        return { tex: `\\left(${inner.tex}\\right)`, atomic: true };
      }
      case "bar": {
        this.barDepth += 1;
        const inner = this.expression();
        this.barDepth -= 1;
        if (this.peek()?.type === "bar") this.next();
        return { tex: `\\left|${inner.tex}\\right|`, atomic: true };
      }
      case "comma":
        return { tex: ",\\;", atomic: false };
      case "compare":
        return { tex: COMPARISONS[token.value] ?? token.value, atomic: false };
      case "rparen":
        return { tex: "\\right)", atomic: true };
      default:
        return { tex: escapeLatexText(token.value), atomic: true };
    }
  }

  private identifier(name: string): LatexNode {
    const next = this.peek();
    if (next?.type === "lparen") {
      this.next();
      const args: string[] = [];
      if (this.peek()?.type !== "rparen") {
        args.push(this.expression().tex);
        while (this.peek()?.type === "comma") {
          this.next();
          args.push(this.expression().tex);
        }
      }
      if (this.peek()?.type === "rparen") this.next();
      return { tex: applyFunction(name, args), atomic: true };
    }
    // √9 without parentheses: treat the next factor as the radicand.
    if ((name === "sqrt" || name === "cbrt") && this.startsFactor(next)) {
      const arg = this.unary();
      return {
        tex: name === "sqrt" ? `\\sqrt{${arg.tex}}` : `\\sqrt[3]{${arg.tex}}`,
        atomic: true
      };
    }
    return { tex: symbol(name), atomic: true };
  }
}

/** Converts an expression (possibly partial) into a LaTeX string. */
export function toLatex(source: string): string {
  const text = (source ?? "").trim();
  if (text.length === 0) return "";
  try {
    const tokens = tokenize(normalize(text));
    if (tokens.length === 0) return "";
    const parts: string[] = [];
    let current: Token[] = [];
    let depth = 0;
    const flush = (comparison?: Token) => {
      if (current.length > 0) parts.push(new LatexParser(current).parse());
      current = [];
      if (comparison) parts.push(COMPARISONS[comparison.value] ?? comparison.value);
    };
    for (const token of tokens) {
      if (token.type === "lparen") depth += 1;
      if (token.type === "rparen") depth = Math.max(0, depth - 1);
      if (token.type === "compare" && depth === 0) flush(token);
      else current.push(token);
    }
    flush();
    return parts.filter((part) => part.length > 0).join(" ");
  } catch {
    // The tokenizer rejected a character; typeset the source literally so the
    // display still shows what the user wrote instead of blowing up.
    return `\\text{${escapeLatexText(text)}}`;
  }
}
