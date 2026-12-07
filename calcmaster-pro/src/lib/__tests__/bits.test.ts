// Tests for the BigInt programmer math and IEEE-754 inspection.

import { describe, expect, it } from "vitest";
import {
  applyBinary,
  bitAt,
  decodeFloat32,
  decodeFloat64,
  encodeFloat32,
  encodeFloat64,
  formatInteger,
  maskFor,
  normalize,
  notBits,
  parseInteger,
  toBitString,
  toggleBit
} from "../bits";

describe("integer parsing and formatting", () => {
  it("masks to the configured width", () => {
    expect(maskFor(8)).toBe(0xffn);
    expect(normalize(0x1234n, 8)).toBe(0x34n);
    expect(normalize(-1n, 8)).toBe(0xffn);
  });

  it("parses bases with prefixes and rejects out-of-range values", () => {
    expect(parseInteger("FF", 16, 8)).toEqual({ ok: true, value: 255n });
    expect(parseInteger("0xff", 16, 8)).toEqual({ ok: true, value: 255n });
    expect(parseInteger("0b1010", 2, 8)).toEqual({ ok: true, value: 10n });
    expect(parseInteger("377", 8, 8)).toEqual({ ok: true, value: 255n });
    expect(parseInteger("777", 8, 8).ok).toBe(false);
    expect(parseInteger("1FF", 16, 8).ok).toBe(false);
    expect(parseInteger("12", 2, 8).ok).toBe(false);
    expect(parseInteger("", 10, 8).ok).toBe(false);
    expect(parseInteger("zz", 16, 32).ok).toBe(false);
  });

  it("stores a negative decimal as two's complement", () => {
    const parsed = parseInteger("-1", 10, 8);
    expect(parsed).toEqual({ ok: true, value: 255n });
  });

  it("formats signed and unsigned interpretations", () => {
    expect(formatInteger(0xffn, 10, 8, "unsigned")).toBe("255");
    expect(formatInteger(0xffn, 10, 8, "signed")).toBe("-1");
    expect(formatInteger(0xffffffffffffffffn, 10, 64, "signed")).toBe("-1");
    expect(formatInteger(0x8000000000000000n, 10, 64, "signed")).toBe(
      "-9223372036854775808"
    );
    expect(formatInteger(0xffn, 16, 8)).toBe("FF");
  });

  it("groups bits in fours", () => {
    expect(toBitString(0xffn, 8)).toBe("1111 1111");
    expect(toBitString(0x1234n, 16)).toBe("0001 0010 0011 0100");
    expect(toBitString(0n, 64).split(" ")).toHaveLength(16);
  });

  it("reads and flips single bits", () => {
    expect(bitAt(0b1000n, 3, 8)).toBe(1);
    expect(bitAt(0b1000n, 2, 8)).toBe(0);
    expect(bitAt(0b1000n, 99, 8)).toBe(0);
    expect(toggleBit(0n, 7, 8)).toBe(0x80n);
    expect(toggleBit(0x80n, 7, 8)).toBe(0n);
  });
});

describe("bitwise operations beyond 32 bits", () => {
  const big = 0xfedcba9876543210n;

  it("AND, OR and XOR keep all 64 bits", () => {
    expect(applyBinary("or", 1n << 40n, 1n, 64)).toEqual({ ok: true, value: (1n << 40n) | 1n });
    expect(applyBinary("and", big, 0xffff0000ffff0000n, 64)).toEqual({
      ok: true,
      value: big & 0xffff0000ffff0000n
    });
    expect(applyBinary("xor", big, big, 64)).toEqual({ ok: true, value: 0n });
  });

  it("NOT within the width", () => {
    expect(notBits(0n, 64)).toBe(maskFor(64));
    expect(notBits(0n, 8)).toBe(0xffn);
    expect(notBits(0xffn, 8)).toBe(0n);
  });

  it("shifts by more than 32 bits", () => {
    expect(applyBinary("shl", 1n, 40n, 64)).toEqual({ ok: true, value: 1n << 40n });
    expect(applyBinary("shr", 1n << 40n, 33n, 64)).toEqual({ ok: true, value: 128n });
    expect(applyBinary("shr", 1n, 64n, 64)).toEqual({ ok: true, value: 0n });
    expect(applyBinary("shl", 1n, -1n, 64).ok).toBe(false);
  });

  it("rotates within the width and wraps the count", () => {
    expect(applyBinary("rol", 1n, 4n, 64)).toEqual({ ok: true, value: 16n });
    expect(applyBinary("ror", 16n, 4n, 64)).toEqual({ ok: true, value: 1n });
    expect(applyBinary("rol", 1n, 64n, 64)).toEqual({ ok: true, value: 1n });
    expect(applyBinary("rol", 0x8000000000000000n, 1n, 64)).toEqual({ ok: true, value: 1n });
    expect(applyBinary("rol", 0x80n, 1n, 8)).toEqual({ ok: true, value: 1n });
  });

  it("masks results to a narrower width", () => {
    expect(applyBinary("shl", 0xffn, 4n, 8)).toEqual({ ok: true, value: 0xf0n });
  });
});

describe("IEEE-754 decoding", () => {
  it("decodes binary64 one exactly", () => {
    const one = decodeFloat64(0x3ff0000000000000n);
    expect(one.value).toBe(1);
    expect(one.sign).toBe(0);
    expect(one.exponent).toBe(1023);
    expect(one.unbiasedExponent).toBe(0);
    expect(one.mantissa).toBe(0n);
    expect(one.isNaN).toBe(false);
    expect(one.isInfinite).toBe(false);
  });

  it("decodes binary32 π approximately", () => {
    const pi = decodeFloat32(0x40490fdb);
    expect(pi.value).toBeCloseTo(Math.PI, 6);
    expect(pi.exponent).toBe(128);
    expect(pi.unbiasedExponent).toBe(1);
    expect(pi.mantissaBits).toBe(23);
    expect(pi.exponentBits).toBe(8);
  });

  it("classifies special values", () => {
    expect(decodeFloat64(0x7ff8000000000000n).isNaN).toBe(true);
    expect(decodeFloat64(0x7ff0000000000000n).isInfinite).toBe(true);
    expect(decodeFloat64(0xfff0000000000000n).value).toBe(-Infinity);
    const subnormal = decodeFloat64(1n);
    expect(subnormal.isSubnormal).toBe(true);
    expect(subnormal.exponent).toBe(0);
    expect(subnormal.value).toBeGreaterThan(0);
    const negativeZero = decodeFloat64(1n << 63n);
    expect(negativeZero.sign).toBe(1);
    expect(Object.is(negativeZero.value, -0)).toBe(true);
  });

  it("round-trips through encoding", () => {
    expect(encodeFloat64(1)).toBe(0x3ff0000000000000n);
    expect(encodeFloat64(0)).toBe(0n);
    for (const value of [0.1, -2.5, 1e300, Number.MIN_VALUE]) {
      expect(decodeFloat64(encodeFloat64(value)).value).toBe(value);
    }
    expect(encodeFloat32(1.5)).toBe(0x3fc00000);
    for (const value of [0.1, -3.25, 1e30]) {
      expect(decodeFloat32(encodeFloat32(value)).value).toBe(Math.fround(value));
    }
  });
});
