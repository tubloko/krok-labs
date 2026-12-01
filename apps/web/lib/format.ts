// Display-only helpers. Decimal strings are reshaped as text and never converted to Number,
// so a price or amount on screen is exactly the engine's value (rounded only when asked).

export type PnlTone = "positive" | "negative" | "neutral";

const DECIMAL_PATTERN = /^(-?)(\d+)(?:\.(\d+))?$/;

type DecimalParts = { negative: boolean; integerDigits: string; fractionDigits: string };

function splitDecimal(value: string): DecimalParts | null {
  const match = DECIMAL_PATTERN.exec(value);
  if (!match) {
    return null;
  }
  return {
    negative: match[1] === "-",
    integerDigits: match[2] ?? "0",
    fractionDigits: match[3] ?? "",
  };
}

function isAllZeros(digits: string): boolean {
  return /^0*$/.test(digits);
}

function incrementDigits(digits: string): string {
  const result = digits.split("");
  for (let i = result.length - 1; i >= 0; i--) {
    if (result[i] === "9") {
      result[i] = "0";
      continue;
    }
    result[i] = String.fromCharCode((result[i] ?? "0").charCodeAt(0) + 1);
    return result.join("");
  }
  return `1${result.join("")}`;
}

function roundHalfUp(parts: DecimalParts, fractionDigits: number): DecimalParts {
  const paddedFraction = parts.fractionDigits.padEnd(fractionDigits + 1, "0");
  const keptDigits = parts.integerDigits + paddedFraction.slice(0, fractionDigits);
  const firstDroppedDigit = paddedFraction[fractionDigits] ?? "0";
  const roundedDigits = firstDroppedDigit >= "5" ? incrementDigits(keptDigits) : keptDigits;
  const integerLength = roundedDigits.length - fractionDigits;
  return {
    negative: parts.negative,
    integerDigits: roundedDigits.slice(0, integerLength).replace(/^0+(?=\d)/, "") || "0",
    fractionDigits: roundedDigits.slice(integerLength),
  };
}

function groupThousands(integerDigits: string): string {
  return integerDigits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

type FormatDecimalOptions = {
  /** Round half-up to exactly this many decimals; omitted keeps the engine's precision. */
  fractionDigits?: number;
  /** Prefix positive values with "+" (pnl). */
  signed?: boolean;
};

export function formatDecimal(value: string, options: FormatDecimalOptions = {}): string {
  const parsed = splitDecimal(value);
  if (!parsed) {
    return value;
  }
  const parts =
    options.fractionDigits === undefined ? parsed : roundHalfUp(parsed, options.fractionDigits);
  const isZero = isAllZeros(parts.integerDigits) && isAllZeros(parts.fractionDigits);
  const sign = isZero ? "" : parts.negative ? "-" : options.signed ? "+" : "";
  const fraction = parts.fractionDigits ? `.${parts.fractionDigits}` : "";
  return `${sign}${groupThousands(parts.integerDigits)}${fraction}`;
}

/** USDT amounts (notional, pnl, fees) are shown to the cent. */
export function formatUsdt(value: string, options: { signed?: boolean } = {}): string {
  return formatDecimal(value, { fractionDigits: 2, signed: options.signed });
}

/** A fraction string as a percentage: the decimal point moves two digits, as text. */
export function formatPercent(
  fraction: string,
  options: { fractionDigits: number; signed?: boolean },
): string {
  const parts = splitDecimal(fraction);
  if (!parts) {
    return fraction;
  }
  const paddedFraction = parts.fractionDigits.padEnd(2, "0");
  const percentText = `${parts.negative ? "-" : ""}${parts.integerDigits}${paddedFraction.slice(0, 2)}.${paddedFraction.slice(2) || "0"}`;
  return `${formatDecimal(percentText, options)}%`;
}

export function pnlTone(value: string | null): PnlTone {
  const parts = value === null ? null : splitDecimal(value);
  if (!parts || (isAllZeros(parts.integerDigits) && isAllZeros(parts.fractionDigits))) {
    return "neutral";
  }
  return parts.negative ? "negative" : "positive";
}

export const PNL_TONE_CLASS: Record<PnlTone, string> = {
  positive: "text-positive",
  negative: "text-negative",
  neutral: "text-muted-foreground",
};

// Rendered in UTC everywhere: server and browser produce the same text, and the engine,
// candles and scanner all speak UTC.
export function formatUtc(timestamp: string): string {
  const moment = new Date(timestamp);
  if (Number.isNaN(moment.getTime())) {
    return timestamp;
  }
  return `${moment.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

export function formatCountdown(millisecondsLeft: number): string {
  if (millisecondsLeft <= 0) {
    return "expired";
  }
  const totalSeconds = Math.floor(millisecondsLeft / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours > 0) {
    return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  }
  return `${minutes}m ${String(seconds).padStart(2, "0")}s`;
}
