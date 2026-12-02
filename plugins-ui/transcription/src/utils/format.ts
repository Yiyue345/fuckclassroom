export const ESTIMATED_MODEL_SIZES: Record<string, string> = {
  tiny: '约 70 MB',
  'tiny.en': '约 70 MB',
  base: '约 130 MB',
  'base.en': '约 130 MB',
  small: '约 440 MB',
  'small.en': '约 440 MB',
  medium: '约 1.4 GB',
  'medium.en': '约 1.4 GB',
  'large-v1': '约 2.8 GB',
  'large-v2': '约 2.8 GB',
  'large-v3': '约 2.8 GB',
  'large-v3-turbo': '约 1.6 GB',
  turbo: '约 1.6 GB',
}

export function formatBytes(bytes: number | undefined | null): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  const precision = value >= 100 ? 0 : value >= 10 ? 1 : 2
  return `${value.toFixed(precision)} ${units[idx]}`
}

export function encodeModelPath(modelName: string): string {
  return modelName
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/')
}
