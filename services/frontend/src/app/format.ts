import { Lang, Strings } from './i18n';
import { Arrival, Stop } from './models';

// Minute display. The model returns fractional minutes (e.g. 6.42); the user wants whole ones.
export function roundMin(v: number | null | undefined): number {
  return v == null ? 0 : Math.max(0, Math.round(v));
}

export function isNow(v: number | null | undefined): boolean {
  return roundMin(v) < 1;
}

/** The big number: "now" or "6 min". */
export function bigLabel(v: number | null | undefined, t: Strings): string {
  return isNow(v) ? t.now : `${roundMin(v)} ${t.min}`;
}

export type DeltaTone = 'later' | 'earlier' | 'same';

export interface DeltaInfo {
  text: string;
  tone: DeltaTone;
}

/**
 * Difference against TTC's *official prediction* (not against the timetable).
 *
 * The difference is computed on the *already rounded* numbers, so the screen cannot
 * contradict itself: 5.6 -> "6 min" and 4.4 -> "4" must not then read "1 minute later"
 * instead of 2.
 */
export function deltaVsOfficial(a: Arrival, t: Strings): DeltaInfo | null {
  if (a.operator_min == null) { return null; }
  const d = roundMin(a.predicted_min) - roundMin(a.operator_min);
  if (d === 0) { return { text: t.matchesOfficial, tone: 'same' }; }
  return d > 0
    ? { text: `${d} ${t.laterThanOfficial}`, tone: 'later' }
    : { text: `${-d} ${t.earlierThanOfficial}`, tone: 'earlier' };
}

/**
 * The stop name to display in the active language.
 *
 * Falls back to the Georgian name whenever the English one is missing, which is the right
 * default: TTC covers almost every stop, but a blank name would be worse than a Georgian one.
 */
export function stopName(s: Stop, lang: Lang): string {
  return (lang === 'en' ? s.name_en : s.name) || s.name;
}
