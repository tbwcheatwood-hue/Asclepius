// Boolean algebra (truth tables) and elementary set theory.

export type BoolOp = "not" | "and" | "or" | "xor" | "implies" | "iff";

interface BToken {
  type: "ident" | "op" | "lparen" | "rparen" | "const";
  value: string;
  start: number;
}

const OP_WORDS: Record<string, BoolOp> = {
  "!": "not",
  "¬": "not",
  "~": "not",
  not: "not",
  "&": "and",
  "&&": "and",
  and: "and",
  "∧": "and",
  "|": "or",
  "||": "or",
  or: "or",
  "∨": "or",
  xor: "xor",
  "⊕": "xor",
  "^": "xor",
  "->": "implies",
  "=>": "implies",
  "→": "implies",
  implies: "implies",
  "<->": "iff",
  "<=>": "iff",
  "↔": "iff",
  iff: "iff",
  "≡": "iff"
};

const PRECEDENCE: Record<BoolOp, number> = {
  iff: 1,
  implies: 2,
  or: 3,
  xor: 3,
  and: 4,
  not: 5
};

function tokenizeB(src: string): BToken[] {
  const tokens: BToken[] = [];
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (/\s/.test(c)) {
      i++;
      continue;
    }
    if (/[A-Za-z]/.test(c)) {
      let j = i;
      while (j < src.length && /[A-Za-z0-9_]/.test(src[j])) j++;
      const word = src.slice(i, j);
      const lower = word.toLowerCase();
      if (lower === "true" || lower === "t" || lower === "false" || lower === "f") {
        tokens.push({ type: "const", value: lower === "true" || lower === "t" ? "1" : "0", start: i });
      } else if (OP_WORDS[lower]) {
        tokens.push({ type: "op", value: OP_WORDS[lower], start: i });
      } else {
        tokens.push({ type: "ident", value: word, start: i });
      }
      i = j;
      continue;
    }
    if (c === "(") {
      tokens.push({ type: "lparen", value: c, start: i++ });
      continue;
    }
    if (c === ")") {
      tokens.push({ type: "rparen", value: c, start: i++ });
      continue;
    }
    const two = src.slice(i, i + 3);
    if (two === "<=>") {
      tokens.push({ type: "op", value: "iff", start: i });
      i += 3;
      continue;
    }
    const pair = src.slice(i, i + 2);
    if (pair === "->" || pair === "=>") {
      tokens.push({ type: "op", value: "implies", start: i });
      i += 2;
      continue;
    }
    const single = OP_WORDS[c];
    if (single) {
      tokens.push({ type: "op", value: single, start: i++ });
      continue;
    }
    throw new Error(`Unexpected character "${c}" at position ${i + 1}`);
  }
  return tokens;
}

class BoolParser {
  private pos = 0;
  variables = new Set<string>();
  constructor(private tokens: BToken[]) {}

  parse(): (env: Record<string, boolean>) => boolean {
    const fn = this.parseBinary(1);
    if (this.pos < this.tokens.length) {
      throw new Error(`Unexpected "${this.tokens[this.pos].value}"`);
    }
    return fn;
  }

  private parseBinary(minPrec: number): (env: Record<string, boolean>) => boolean {
    let left = this.parseUnary();
    for (;;) {
      const t = this.tokens[this.pos];
      if (!t || t.type !== "op") break;
      const op = t.value as BoolOp;
      const prec = PRECEDENCE[op];
      if (!prec || prec < minPrec || op === "not") break;
      this.pos++;
      const nextMin = op === "implies" || op === "iff" ? prec + 1 : prec + 1;
      const right = this.parseBinary(nextMin);
      const l = left;
      left = (env) => apply(op, l(env), right(env));
    }
    return left;
  }

  private parseUnary(): (env: Record<string, boolean>) => boolean {
    const t = this.tokens[this.pos];
    if (!t) throw new Error("Expression ends unexpectedly");
    if (t.type === "op" && t.value === "not") {
      this.pos++;
      const inner = this.parseUnary();
      return (env) => !inner(env);
    }
    if (t.type === "lparen") {
      this.pos++;
      const inner = this.parseBinary(1);
      if (this.tokens[this.pos]?.type !== "rparen") throw new Error("Missing closing parenthesis");
      this.pos++;
      return inner;
    }
    if (t.type === "const") {
      this.pos++;
      const v = t.value === "1";
      return () => v;
    }
    if (t.type === "ident") {
      this.pos++;
      this.variables.add(t.value);
      return (env) => Boolean(env[t.value]);
    }
    throw new Error(`Unexpected "${t.value}"`);
  }
}

function apply(op: BoolOp, a: boolean, b: boolean): boolean {
  switch (op) {
    case "and":
      return a && b;
    case "or":
      return a || b;
    case "xor":
      return a !== b;
    case "implies":
      return !a || b;
    case "iff":
      return a === b;
    default:
      return false;
  }
}

export interface TruthRow {
  values: boolean[];
  result: boolean;
}

export interface TruthTable {
  variables: string[];
  rows: TruthRow[];
  classification: "tautology" | "contradiction" | "contingent";
  trueCount: number;
}

export function truthTable(source: string): TruthTable {
  if (!source.trim()) throw new Error("Enter a Boolean expression, for example A ∧ (B ∨ ¬C).");
  const tokens = tokenizeB(source);
  const parser = new BoolParser(tokens);
  const fn = parser.parse();
  const variables = [...parser.variables].sort();
  if (variables.length > 6) {
    throw new Error("At most 6 variables are supported (64 rows).");
  }
  const rows: TruthRow[] = [];
  const total = 1 << variables.length;
  for (let mask = 0; mask < total; mask++) {
    const env: Record<string, boolean> = {};
    const values: boolean[] = [];
    variables.forEach((name, idx) => {
      const bit = (mask >> (variables.length - 1 - idx)) & 1;
      env[name] = bit === 1;
      values.push(bit === 1);
    });
    rows.push({ values, result: fn(env) });
  }
  const trueCount = rows.filter((r) => r.result).length;
  const classification =
    trueCount === rows.length ? "tautology" : trueCount === 0 ? "contradiction" : "contingent";
  return { variables, rows, classification, trueCount };
}

// ---------------------------------------------------------------------------
// Set theory
// ---------------------------------------------------------------------------

export type SetValue = string;

const compareValues = (a: SetValue, b: SetValue, numeric: boolean): number =>
  numeric ? Number(a) - Number(b) : a.localeCompare(b, undefined, { numeric: true });

export function parseSet(text: string): SetValue[] {
  const cleaned = text.replace(/[{}[\]()]/g, " ");
  const parts = cleaned
    .split(/[,;\s]+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
  const unique = [...new Set(parts)];
  const numeric = unique.every((p) => Number.isFinite(Number(p)));
  return unique.sort((a, b) => compareValues(a, b, numeric));
}

export interface SetOps {
  a: SetValue[];
  b: SetValue[];
  union: SetValue[];
  intersection: SetValue[];
  difference: SetValue[];
  symmetric: SetValue[];
  aSubsetB: boolean;
  bSubsetA: boolean;
  productSize: number;
  empty: boolean;
}

export function setOperations(a: SetValue[], b: SetValue[]): SetOps {
  const setA = new Set(a);
  const setB = new Set(b);
  // Results used to be sorted with the default lexicographic order, so a union
  // of {2, 10} came back as {10, 2} while the inputs were shown numerically.
  const numeric = [...a, ...b].every((value) => Number.isFinite(Number(value)));
  const sortValues = (values: SetValue[]) =>
    [...values].sort((x, y) => compareValues(x, y, numeric));
  const union = sortValues([...new Set([...a, ...b])]);
  const intersection = sortValues(a.filter((x) => setB.has(x)));
  const difference = sortValues(a.filter((x) => !setB.has(x)));
  const symmetric = union.filter((x) => setA.has(x) !== setB.has(x));
  return {
    a,
    b,
    union,
    intersection,
    difference,
    symmetric,
    aSubsetB: a.every((x) => setB.has(x)),
    bSubsetA: b.every((x) => setA.has(x)),
    productSize: a.length * b.length,
    empty: a.length === 0
  };
}

export const renderSet = (s: SetValue[]): string =>
  s.length === 0 ? "∅" : `{ ${s.join(", ")} }`;
