// Unit conversion with explicit dimensional bookkeeping.

export interface Unit {
  id: string;
  name: string;
  symbol: string;
  /** Multiplier to the category's base unit. */
  factor: number;
  /** Added after multiplying, needed for temperature scales. */
  offset?: number;
}

export interface UnitCategory {
  id: string;
  name: string;
  dimension: string;
  base: string;
  units: Unit[];
}

const u = (id: string, name: string, symbol: string, factor: number, offset?: number): Unit => ({
  id,
  name,
  symbol,
  factor,
  offset
});

export const UNIT_CATEGORIES: UnitCategory[] = [
  {
    id: "length",
    name: "Length",
    dimension: "L",
    base: "m",
    units: [
      u("m", "metre", "m", 1),
      u("km", "kilometre", "km", 1000),
      u("cm", "centimetre", "cm", 0.01),
      u("mm", "millimetre", "mm", 0.001),
      u("µm", "micrometre", "µm", 1e-6),
      u("nm", "nanometre", "nm", 1e-9),
      u("mi", "mile", "mi", 1609.344),
      u("yd", "yard", "yd", 0.9144),
      u("ft", "foot", "ft", 0.3048),
      u("in", "inch", "in", 0.0254),
      u("nmi", "nautical mile", "nmi", 1852),
      u("au", "astronomical unit", "au", 1.495978707e11),
      u("ly", "light year", "ly", 9.4607304725808e15)
    ]
  },
  {
    id: "mass",
    name: "Mass",
    dimension: "M",
    base: "kg",
    units: [
      u("kg", "kilogram", "kg", 1),
      u("g", "gram", "g", 0.001),
      u("mg", "milligram", "mg", 1e-6),
      u("t", "tonne", "t", 1000),
      u("lb", "pound", "lb", 0.45359237),
      u("oz", "ounce", "oz", 0.028349523125),
      u("st", "stone", "st", 6.35029318),
      u("gr", "grain", "gr", 6.479891e-5),
      u("u", "atomic mass unit", "u", 1.66053906660e-27)
    ]
  },
  {
    id: "time",
    name: "Time",
    dimension: "T",
    base: "s",
    units: [
      u("s", "second", "s", 1),
      u("ms", "millisecond", "ms", 0.001),
      u("min", "minute", "min", 60),
      u("h", "hour", "h", 3600),
      u("d", "day", "d", 86400),
      u("wk", "week", "wk", 604800),
      u("yr", "Julian year", "yr", 31557600),
      u("dec", "decade", "dec", 315576000)
    ]
  },
  {
    id: "temperature",
    name: "Temperature",
    dimension: "Θ",
    base: "K",
    units: [
      u("K", "kelvin", "K", 1),
      u("C", "degree Celsius", "°C", 1, 273.15),
      u("F", "degree Fahrenheit", "°F", 5 / 9, 255.3722222222222),
      u("R", "degree Rankine", "°R", 5 / 9)
    ]
  },
  {
    id: "area",
    name: "Area",
    dimension: "L²",
    base: "m²",
    units: [
      u("m2", "square metre", "m²", 1),
      u("km2", "square kilometre", "km²", 1e6),
      u("cm2", "square centimetre", "cm²", 1e-4),
      u("ha", "hectare", "ha", 10000),
      u("acre", "acre", "ac", 4046.8564224),
      u("ft2", "square foot", "ft²", 0.09290304),
      u("in2", "square inch", "in²", 0.00064516),
      u("mi2", "square mile", "mi²", 2589988.110336)
    ]
  },
  {
    id: "volume",
    name: "Volume",
    dimension: "L³",
    base: "m³",
    units: [
      u("m3", "cubic metre", "m³", 1),
      u("L", "litre", "L", 0.001),
      u("mL", "millilitre", "mL", 1e-6),
      u("cm3", "cubic centimetre", "cm³", 1e-6),
      u("ft3", "cubic foot", "ft³", 0.028316846592),
      u("gal", "US gallon", "gal", 0.003785411784),
      u("qt", "US quart", "qt", 0.000946352946),
      u("pt", "US pint", "pt", 0.000473176473),
      u("cup", "US cup", "cup", 0.0002365882365),
      u("floz", "US fluid ounce", "fl oz", 2.95735295625e-5),
      u("tbsp", "tablespoon", "tbsp", 1.478676478125e-5),
      u("tsp", "teaspoon", "tsp", 4.92892159375e-6)
    ]
  },
  {
    id: "speed",
    name: "Speed",
    dimension: "L·T⁻¹",
    base: "m/s",
    units: [
      u("mps", "metre per second", "m/s", 1),
      u("kmh", "kilometre per hour", "km/h", 1 / 3.6),
      u("mph", "mile per hour", "mph", 0.44704),
      u("kn", "knot", "kn", 0.5144444444444445),
      u("fps", "foot per second", "ft/s", 0.3048),
      u("c", "speed of light", "c", 299792458)
    ]
  },
  {
    id: "energy",
    name: "Energy",
    dimension: "M·L²·T⁻²",
    base: "J",
    units: [
      u("J", "joule", "J", 1),
      u("kJ", "kilojoule", "kJ", 1000),
      u("cal", "calorie", "cal", 4.184),
      u("kcal", "kilocalorie", "kcal", 4184),
      u("Wh", "watt-hour", "Wh", 3600),
      u("kWh", "kilowatt-hour", "kWh", 3.6e6),
      u("eV", "electronvolt", "eV", 1.602176634e-19),
      u("BTU", "British thermal unit", "BTU", 1055.05585262),
      u("erg", "erg", "erg", 1e-7)
    ]
  },
  {
    id: "power",
    name: "Power",
    dimension: "M·L²·T⁻³",
    base: "W",
    units: [
      u("W", "watt", "W", 1),
      u("kW", "kilowatt", "kW", 1000),
      u("MW", "megawatt", "MW", 1e6),
      u("hp", "mechanical horsepower", "hp", 745.6998715822702),
      u("PS", "metric horsepower", "PS", 735.49875)
    ]
  },
  {
    id: "pressure",
    name: "Pressure",
    dimension: "M·L⁻¹·T⁻²",
    base: "Pa",
    units: [
      u("Pa", "pascal", "Pa", 1),
      u("kPa", "kilopascal", "kPa", 1000),
      u("MPa", "megapascal", "MPa", 1e6),
      u("bar", "bar", "bar", 100000),
      u("atm", "standard atmosphere", "atm", 101325),
      u("psi", "pound per square inch", "psi", 6894.757293168),
      u("torr", "torr", "Torr", 133.32236842105263),
      u("mmHg", "millimetre of mercury", "mmHg", 133.322387415)
    ]
  },
  {
    id: "angle",
    name: "Angle",
    dimension: "angle",
    base: "rad",
    units: [
      u("rad", "radian", "rad", 1),
      u("deg", "degree", "°", Math.PI / 180),
      u("grad", "gradian", "grad", Math.PI / 200),
      u("turn", "turn", "turn", 2 * Math.PI),
      u("arcmin", "arcminute", "′", Math.PI / 10800),
      u("arcsec", "arcsecond", "″", Math.PI / 648000)
    ]
  },
  {
    id: "data",
    name: "Data",
    dimension: "data",
    base: "byte",
    units: [
      u("bit", "bit", "b", 0.125),
      u("byte", "byte", "B", 1),
      u("kB", "kilobyte (1000 B)", "kB", 1000),
      u("MB", "megabyte (10⁶ B)", "MB", 1e6),
      u("GB", "gigabyte (10⁹ B)", "GB", 1e9),
      u("TB", "terabyte (10¹² B)", "TB", 1e12),
      u("KiB", "kibibyte", "KiB", 1024),
      u("MiB", "mebibyte", "MiB", 1048576),
      u("GiB", "gibibyte", "GiB", 1073741824)
    ]
  }
];

export interface Conversion {
  value: number;
  from: Unit;
  to: Unit;
  baseValue: number;
  dimension: string;
  equation: string;
}

const trim = (n: number): string => {
  if (!Number.isFinite(n)) return String(n);
  const abs = Math.abs(n);
  if (abs !== 0 && (abs >= 1e9 || abs < 1e-6)) return n.toExponential(9);
  return Number(n.toPrecision(12)).toString();
};

export function convert(categoryId: string, fromId: string, toId: string, value: number): Conversion | null {
  const category = UNIT_CATEGORIES.find((c) => c.id === categoryId);
  if (!category) return null;
  const from = category.units.find((x) => x.id === fromId);
  const to = category.units.find((x) => x.id === toId);
  if (!from || !to) return null;
  const baseValue = value * from.factor + (from.offset ?? 0);
  const result = (baseValue - (to.offset ?? 0)) / to.factor;
  return {
    value: result,
    from,
    to,
    baseValue,
    dimension: category.dimension,
    equation: `${trim(value)} ${from.symbol} = ${trim(result)} ${to.symbol}`
  };
}

export function categoryOf(id: string): UnitCategory | undefined {
  return UNIT_CATEGORIES.find((c) => c.id === id);
}
