const IDENTIFIER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/

export function isValidLessonIdentifier(value: string): boolean {
  return IDENTIFIER_PATTERN.test(value.trim())
}

export function parseLessonContextFromUrl(): { courseId: string; lessonId: string } {
  if (typeof window === 'undefined') return { courseId: '', lessonId: '' }

  const readFromParams = (params: URLSearchParams) => ({
    courseId: (params.get('course_id') ?? params.get('courseId') ?? '').trim(),
    lessonId: (params.get('lesson_id') ?? params.get('lessonId') ?? '').trim(),
  })

  const searchParams = new URLSearchParams(window.location.search)
  const fromSearch = readFromParams(searchParams)

  const rawHash = window.location.hash.replace(/^#/, '')
  let fromHash = { courseId: '', lessonId: '' }
  if (rawHash) {
    const queryIdx = rawHash.indexOf('?')
    const hashQuery = queryIdx >= 0 ? rawHash.slice(queryIdx + 1) : rawHash
    fromHash = readFromParams(new URLSearchParams(hashQuery))
  }

  return {
    courseId: fromSearch.courseId || fromHash.courseId,
    lessonId: fromSearch.lessonId || fromHash.lessonId,
  }
}

export function formatBytes(bytes: number | undefined | null): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '0 B'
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

export function formatDateTime(iso: string | undefined | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date)
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // Fallback below
  }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', 'true')
    area.style.position = 'fixed'
    area.style.opacity = '0'
    area.style.pointerEvents = 'none'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}
