// One place for the app's colours, type sizes and spacing. Light mode only (app.json sets
// userInterfaceStyle "light"); every text colour here keeps at least 4.5:1 contrast on its
// background. Tap targets in driving use are larger than the iOS 44 pt minimum.

export const colors = {
  background: '#F2F2F7', // iOS grouped background
  card: '#FFFFFF',
  text: '#111827',
  secondary: '#4B5563',
  border: '#D1D5DB',
  accent: '#0E7490', // SALUS teal
  accentSoft: '#E0F2F7',
  ok: '#15803D',
  okSoft: '#DCFCE7',
  danger: '#B91C1C',
  dangerSoft: '#FEE2E2',
  warning: '#9A3412',
  warningSoft: '#FFEDD5',
  preview: '#6D28D9',
  previewSoft: '#EDE9FE',
  onColor: '#FFFFFF',
} as const;

export const type = {
  caption: 13,
  body: 16,
  bodyLarge: 18,
  title: 22,
  hero: 32,
} as const;

export const space = { xs: 4, s: 8, m: 12, l: 16, xl: 24 } as const;

/** Minimum height of anything tappable; driving controls use `tapDriving`. */
export const tap = { min: 48, driving: 64 } as const;

export const radius = { s: 8, m: 12, l: 16 } as const;
