import type { Zone, ZoneKey } from '../types/report';

/** Altman Z'' (1995 non-manufacturer revision). Thresholds are published constants, not tuned values. */
export const Z_SAFE_ABOVE = 2.6;
export const Z_DISTRESS_BELOW = 1.1;

export type IconName = 'tick' | 'caution' | 'warning' | 'dashed';

export interface ZoneMeta {
  key: ZoneKey;
  /** the word that always accompanies the colour */
  label: 'Safe' | 'Grey' | 'Distress' | 'Incomplete';
  icon: IconName;
  blurb: string;
}

export const ZONES: Record<ZoneKey, ZoneMeta> = {
  safe: { key: 'safe', label: 'Safe', icon: 'tick', blurb: 'Above 2.6' },
  grey: { key: 'grey', label: 'Grey', icon: 'caution', blurb: '1.1 to 2.6' },
  distress: { key: 'distress', label: 'Distress', icon: 'warning', blurb: 'Below 1.1' },
  unknown: { key: 'unknown', label: 'Incomplete', icon: 'dashed', blurb: 'Not computed' },
};

export function zoneKey(zone: Zone | null | undefined): ZoneKey {
  return zone ?? 'unknown';
}

export function zoneForScore(z: number | null): Zone | null {
  if (z == null) return null;
  return z > Z_SAFE_ABOVE ? 'safe' : z >= Z_DISTRESS_BELOW ? 'grey' : 'distress';
}

/** Dev-only preview: `?zone=safe|grey|distress|unknown` (also in the hash query). Production builds ignore it unless VITE_ENABLE_ZONE_PREVIEW=true. */
export function readForcedZone(hashSearch: string): ZoneKey | null {
  const allowed = import.meta.env.DEV || import.meta.env.VITE_ENABLE_ZONE_PREVIEW === 'true';
  if (!allowed) return null;
  const read = (s: string) => new URLSearchParams(s).get('zone');
  const v = read(hashSearch) ?? read(window.location.search);
  return v && v in ZONES ? (v as ZoneKey) : null;
}
