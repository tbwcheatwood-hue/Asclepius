// Integer and IEEE-754 bit manipulation for the programmer panel. Everything is
// BigInt so 64-bit values do not inherit JavaScript's 32-bit bitwise truncation.
// User input is never trusted: parse helpers return a Result instead of throwing.

export type BitWidth = 8 | 16 | 32 | 64;
export type Signedness = "unsigned" | "signed";
export type NumberBase = 2 | 8 | 10 | 16;
export type BitOp = "and" | "or" | "xor";

export type BitResult<T> = { ok: true; value: T } | { ok: false; error: string };

export function maskFor(width: BitWidth): bigint {
  return (1n << BigInt(width)) - 1n;
}

/** Wraps any integer into the unsigned range of `width` (two's complement). */
export function normalize(value: bigint, width: BitWidth): bigint {
  return ((value % (1n << BigInt(width))) + (1n << BigInt(width))) % (1n << BigInt(width));
}

function digitPattern(base: NumberBase): RegExp {
  switch (base) {
    case 2:
      return /^[01]+$/;
    case 8:
      return /^[0-7]+$/;
    case 10:
      return /^[0-9]+$/;
    default:
      return /^[0-9a-f]+$/i;
  }
}

function stripPrefix(text: string, base: NumberBase): string {
  const trimmed = text.trim().replace(/[\s_]/g, "");
  const lower = trimmed.toLowerCase();
  if (base === 16 && lower.startsWith("0x")) return trimmed.slice(2);
  if (base === 8 && lower.startsWith("0o")) return trimmed.slice(2);
  if (base === 2 && lower.startsWith("0b")) return trimmed.slice(2);
  return trimmed;
}

/**
 * Parses an integer literal for `base`. A leading minus sign is accepted and
 * stored as its two's-complement pattern; magnitudes beyond the width are
 * rejected rather than silently wrapped.
 */
export function parseInteger(
  text: string,
  base: NumberBase,
  width: BitWidth
): BitResult<bigint> {
  const raw = stripPrefix(text, base);
  if (raw.length === 0) return { ok: false, error: "Enter a value." };
  const negative = base === 10 && raw.startsWith("-");
  const digits = negative ? raw.slice(1) : raw;
  if (!digitPattern(base).test(digits)) {
    return { ok: false, error: `Not a base-${base} integer.` };
  }
  let magnitude: bigint;
  try {
    magnitude = BigInt(
      base === 10 ? digits : `${base === 16 ? "0x" : base === 8 ? "0o" : "0b"}${digits}`
    );
  } catch {
    return { ok: false, error: `Not a base-${base} integer.` };
  }
  if (magnitude > maskFor(width)) {
    return { ok: false, error: `That value needs more than ${width} bits.` };
  }
  return { ok: true, value: negative ? normalize(-magnitude, width) : magnitude };
}

/** Formats the unsigned pattern, or its signed interpretation, in `base`. */
export function formatInteger(
  value: bigint,
  base: NumberBase,
  width: BitWidth,
  signedness: Signedness = "unsigned"
): string {
  const masked = normalize(value, width);
  const negative =
    signedness === "signed" && ((masked >> BigInt(width - 1)) & 1n) === 1n;
  if (negative) {
    const magnitude = (1n << BigInt(width)) - masked;
    return `-${magnitude.toString(base).toUpperCase()}`;
  }
  return masked.toString(base).toUpperCase();
}

/** Binary with a space every four bits, most significant first. */
export function toBitString(value: bigint, width: BitWidth): string {
  const padded = normalize(value, width).toString(2).padStart(width, "0");
  return padded.match(/.{1,4}/g)?.join(" ") ?? padded;
}

export function bitAt(value: bigint, index: number, width: BitWidth): 0 | 1 {
  if (index < 0 || index >= width) return 0;
  return Number((normalize(value, width) >> BigInt(index)) & 1n) === 1 ? 1 : 0;
}

export function toggleBit(value: bigint, index: number, width: BitWidth): bigint {
  if (index < 0 || index >= width) return normalize(value, width);
  return normalize(value ^ (1n << BigInt(index)), width);
}

export function notBits(value: bigint, width: BitWidth): bigint {
  return normalize(~value, width);
}

function rotation(value: bigint, count: bigint, width: BitWidth, direction: 1 | -1): bigint {
  const w = BigInt(width);
  const shift = ((count % w) + w) % w;
  if (shift === 0n) return normalize(value, width);
  const bits = normalize(value, width);
  if (direction === 1) {
    return normalize((bits << shift) | (bits >> (w - shift)), width);
  }
  return normalize((bits >> shift) | (bits << (w - shift)), width);
}

/** Applies a bitwise or rotate/shift operation within the configured width. */
export function applyBinary(
  op: BitOp | "shl" | "shr" | "rol" | "ror",
  a: bigint,
  b: bigint,
  width: BitWidth
): BitResult<bigint> {
  const left = normalize(a, width);
  switch (op) {
    case "and":
      return { ok: true, value: normalize(left & normalize(b, width), width) };
    case "or":
      return { ok: true, value: normalize(left | normalize(b, width), width) };
    case "xor":
      return { ok: true, value: normalize(left ^ normalize(b, width), width) };
    case "shl": {
      if (b < 0n) return { ok: false, error: "A left shift needs a non-negative count." };
      if (b >= BigInt(width)) return { ok: true, value: 0n };
      return { ok: true, value: normalize(left << b, width) };
    }
    case "shr": {
      if (b < 0n) return { ok: false, error: "A right shift needs a non-negative count." };
      if (b >= BigInt(width)) return { ok: true, value: 0n };
      // Logical shift: fills with zeros regardless of the signed interpretation.
      return { ok: true, value: normalize(left >> b, width) };
    }
    case "rol":
      return { ok: true, value: rotation(left, b, width, 1) };
    case "ror":
      return { ok: true, value: rotation(left, b, width, -1) };
    default:
      return { ok: false, error: "Unknown operation." };
  }
}

export interface FloatFields {
  width: 32 | 64;
  sign: 0 | 1;
  /** Raw exponent field (biased). */
  exponent: number;
  /** Exponent after removing the bias, or 1 - bias for subnormals. */
  unbiasedExponent: number;
  mantissa: bigint;
  /** Mantissa as a fraction of 1 (0 ≤ fraction < 1). */
  fraction: number;
  exponentBits: number;
  mantissaBits: number;
  value: number;
  isSubnormal: boolean;
  isNaN: boolean;
  isInfinite: boolean;
  hex: string;
}

function decode(sign: number, exponent: number, mantissa: bigint, width: 32 | 64, value: number): FloatFields {
  const mantissaBits = width === 64 ? 52 : 23;
  const maxExponent = width === 64 ? 0x7ff : 0xff;
  const bias = width === 64 ? 1023 : 127;
  const isSubnormal = exponent === 0 && mantissa !== 0n;
  return {
    width,
    sign: sign === 1 ? 1 : 0,
    exponent,
    unbiasedExponent: exponent === 0 ? 1 - bias : exponent - bias,
    mantissa,
    fraction: Number(mantissa) / 2 ** mantissaBits,
    exponentBits: width === 64 ? 11 : 8,
    mantissaBits,
    value,
    isSubnormal,
    isNaN: exponent === maxExponent && mantissa !== 0n,
    isInfinite: exponent === maxExponent && mantissa === 0n,
    hex: width === 64
      ? mantissa.toString(16).toUpperCase().padStart(13, "0")
      : mantissa.toString(16).toUpperCase().padStart(6, "0")
  };
}

export function decodeFloat64(bits: bigint): FloatFields {
  const masked = bits & ((1n << 64n) - 1n);
  const sign = Number((masked >> 63n) & 1n);
  const exponent = Number((masked >> 52n) & 0x7ffn);
  const mantissa = masked & ((1n << 52n) - 1n);
  const view = new DataView(new ArrayBuffer(8));
  view.setBigUint64(0, masked, false);
  return decode(sign, exponent, mantissa, 64, view.getFloat64(0, false));
}

export function decodeFloat32(bits: number | bigint): FloatFields {
  // Accept either a uint32 number or a BigInt pattern without mixing the two.
  const asBig = typeof bits === "number" ? BigInt(Math.trunc(bits) >>> 0) : bits;
  const masked = Number(asBig & 0xffffffffn);
  const sign = (masked >>> 31) & 1;
  const exponent = (masked >>> 23) & 0xff;
  const mantissa = BigInt(masked & 0x7fffff);
  const view = new DataView(new ArrayBuffer(4));
  view.setUint32(0, masked, false);
  return decode(sign, exponent, mantissa, 32, view.getFloat32(0, false));
}

export function encodeFloat64(value: number): bigint {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, value, false);
  return view.getBigUint64(0, false);
}

/** Returns the 32-bit pattern of `value` as an unsigned integer. */
export function encodeFloat32(value: number): number {
  const view = new DataView(new ArrayBuffer(4));
  view.setFloat32(0, value, false);
  return view.getUint32(0, false);
}

/** Splits a float's bit pattern into sign / exponent / mantissa fields. */
export function floatFieldsToParts(fields: FloatFields): { sign: string; exponent: string; mantissa: string } {
  const exponentBits = fields.width === 64 ? 11 : 8;
  return {
    sign: String(fields.sign),
    exponent: fields.exponent.toString(2).padStart(exponentBits, "0"),
    mantissa: fields.mantissa.toString(2).padStart(fields.mantissaBits, "0")
  };
}
