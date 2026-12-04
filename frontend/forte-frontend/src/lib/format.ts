import type { Units } from '../types/report';

/** U+2212 so a negative number never relies on a hyphen or on colour. */
export const MINUS = '−';
export const NA = 'n/a';

const SYMBOL: Record<string, string> = { USD: '$', EUR: '€', GBP: '£', INR: '₹', JPY: '¥', CNY: 'CN¥' };

function sym(currency?: string | null): string {
  if (!currency) return '';
  return SYMBOL[currency] ?? `${currency} `;
}

const sign = (neg: boolean) => (neg ? MINUS : '');

/** Money in FULL currency units -> `$3.43B`, `$401.3M`, `−$44.4M`. INR reads in crore / lakh like the Indian reports do. */
export function money(v: number | null | undefined, currency: string | null | undefined = 'USD'): string {
  if (v == null || Number.isNaN(v)) return NA;
  const a = Math.abs(v);
  const s = sym(currency);
  const neg = v < 0;
  if (currency === 'INR') {
    if (a >= 1e7) return `${sign(neg)}${s}${(a / 1e7).toLocaleString('en-IN', { maximumFractionDigits: 2 })} Cr`;
    if (a >= 1e5) return `${sign(neg)}${s}${(a / 1e5).toLocaleString('en-IN', { maximumFractionDigits: 2 })} L`;
  }
  if (a >= 1e12) return `${sign(neg)}${s}${(a / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `${sign(neg)}${s}${(a / 1e9).toFixed(2)}B`;
  if (a >= 1e6) return `${sign(neg)}${s}${(a / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `${sign(neg)}${s}${(a / 1e3).toFixed(1)}K`;
  return `${sign(neg)}${s}${a.toLocaleString('en-US')}`;
}

/** Exact value for tooltips and the source panel: `$3,427,158,000`. */
export function exact(v: number | null | undefined, currency: string | null | undefined = 'USD'): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${sign(v < 0)}${sym(currency)}${Math.abs(Math.round(v)).toLocaleString('en-US')}`;
}

export function pct(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${sign(v < 0)}${Math.abs(v * 100).toFixed(digits)}%`;
}

/** `+27.7%` / `−44.1%`: for changes. */
export function signedPct(v: number | null | undefined, digits = 1): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${v < 0 ? MINUS : '+'}${Math.abs(v * 100).toFixed(digits)}%`;
}

/** Ratios print with two decimals and an x: `3.38x`. */
export function ratio(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${sign(v < 0)}${Math.abs(v).toFixed(2)}x`;
}

export function num(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${sign(v < 0)}${Math.abs(v).toFixed(digits)}`;
}

export function signedNum(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return NA;
  return `${v < 0 ? MINUS : '+'}${Math.abs(v).toFixed(digits)}`;
}

export const fy = (year: number | null | undefined) => (year == null ? NA : `FY${year}`);

export const UNIT_FACTOR: Record<Units, number> = { units: 1, thousands: 1e3, millions: 1e6, billions: 1e9 };

export function mmss(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

export function fileSize(bytes: number): string {
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`;
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`;
  return `${bytes} B`;
}

export function unitLabel(unit: string, currency: string): string {
  const names: Record<string, string> = { units: 'whole units', thousands: 'thousands', millions: 'millions', billions: 'billions', crores: 'crores', lakhs: 'lakhs' };
  return `${currency}, reported in ${names[unit] ?? unit}`;
}

/** Plain-language movement of a line: a sign flip reads as words, not as a huge percentage. */
export function changeText(current: number | null, prior: number | null, changePct: number | null): string {
  if (current != null && prior != null && current * prior < 0) return current > 0 ? 'loss to profit' : 'profit to loss';
  return signedPct(changePct);
}
