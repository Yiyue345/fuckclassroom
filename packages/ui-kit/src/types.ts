export const THEME_TOKEN_NAMES = [
  '--bg',
  '--surface',
  '--surface-subtle',
  '--surface-hover',
  '--text',
  '--text-soft',
  '--text-muted',
  '--border',
  '--border-strong',
  '--primary',
  '--primary-on',
  '--primary-soft',
  '--primary-hover',
  '--green',
  '--green-soft',
  '--amber',
  '--amber-soft',
  '--red',
  '--red-soft',
] as const

export type ThemeTokenName = (typeof THEME_TOKEN_NAMES)[number]

export type FcButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'
export type FcButtonSize = 'sm' | 'md' | 'lg'

export type FcTone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger'
export type FcBannerTone = 'info' | 'success' | 'warning' | 'danger'
export type FcProgressTone = 'primary' | 'success' | 'warning' | 'danger'

export type FcBadgeSize = 'sm' | 'md'
export type FcTabsVariant = 'underline' | 'segmented'

export interface FcTabItem {
  id: string
  label: string
  badge?: string | number
  disabled?: boolean
}

export type FcSortDirection = 'asc' | 'desc' | null

export interface FcTableSortChange {
  key: string
  dir: FcSortDirection
}

export interface FcTableColumn<T = Record<string, unknown>> {
  key: string
  label: string
  width?: string | number
  minWidth?: string | number
  align?: 'left' | 'center' | 'right'
  sortable?: boolean
  numeric?: boolean
  formatter?: (row: T, index: number) => string | number
}
