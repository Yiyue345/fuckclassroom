import type { FileCategory, TermItem } from '../types/classroom'

const TERM_RANGE_SEASON_RE = /^(\d{4})\s*[-–—/]\s*(\d{4})\s*[-–—/_]?\s*([1-4])$/
const TERM_YEAR_SEASON_RE = /^(\d{4})\s*[-–—/_]?\s*([1-4])$/

export function formatTermName(
  term: Pick<TermItem, 'name' | 'year' | 'season'> | null | undefined,
): string {
  if (!term) return ''
  const cleanedName = String(term.name ?? '').trim()
  const cleanedYear = String(term.year ?? '').trim()
  const cleanedSeason = String(term.season ?? '').trim()

  if (!cleanedName) {
    if (cleanedYear && cleanedSeason) {
      return /^\d+$/.test(cleanedSeason)
        ? `${cleanedYear} 第 ${cleanedSeason} 学期`
        : `${cleanedYear} ${cleanedSeason}`
    }
    return cleanedYear || (/^\d+$/.test(cleanedSeason) ? `第 ${cleanedSeason} 学期` : cleanedSeason)
  }

  const rangeMatch = TERM_RANGE_SEASON_RE.exec(cleanedName)
  if (rangeMatch) {
    return `${rangeMatch[1]}-${rangeMatch[2]} 第 ${rangeMatch[3]} 学期`
  }

  const yearMatch = TERM_YEAR_SEASON_RE.exec(cleanedName)
  if (yearMatch) {
    return `${yearMatch[1]} 第 ${yearMatch[2]} 学期`
  }

  if (cleanedYear && cleanedSeason) {
    if (cleanedName === `${cleanedYear}${cleanedSeason}` || cleanedName === cleanedYear) {
      return /^\d+$/.test(cleanedSeason)
        ? `${cleanedYear} 第 ${cleanedSeason} 学期`
        : `${cleanedYear} ${cleanedSeason}`
    }
  }

  return cleanedName
}

const VIDEO_EXTS = new Set(['.mp4', '.m4v', '.webm', '.mkv', '.mov', '.ts', '.flv'])
const AUDIO_EXTS = new Set(['.mp3', '.m4a', '.aac', '.wav', '.ogg', '.flac', '.opus'])
const DOC_EXTS = new Set(['.pdf', '.ppt', '.pptx', '.doc', '.docx', '.txt', '.md', '.srt', '.vtt', '.json'])
const IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'])

export function getFileExtension(name: string): string {
  const clean = name.split(/[?#]/, 1)[0] ?? name
  const idx = clean.lastIndexOf('.')
  return idx >= 0 ? clean.slice(idx).toLowerCase() : ''
}

export function inferFileCategory(name: string): FileCategory {
  const ext = getFileExtension(name)
  if (VIDEO_EXTS.has(ext)) return 'video'
  if (AUDIO_EXTS.has(ext)) return 'audio'
  if (DOC_EXTS.has(ext)) return 'document'
  if (IMAGE_EXTS.has(ext)) return 'image'
  return 'other'
}

export function fileCategoryLabel(category: FileCategory): string {
  switch (category) {
    case 'video':
      return '视频'
    case 'audio':
      return '音频'
    case 'document':
      return '课件/文档'
    case 'image':
      return '图片'
    default:
      return '文件'
  }
}

export function fileCategoryTone(
  category: FileCategory,
): 'primary' | 'success' | 'warning' | 'neutral' {
  switch (category) {
    case 'video':
      return 'primary'
    case 'audio':
      return 'success'
    case 'document':
      return 'warning'
    default:
      return 'neutral'
  }
}

export function isPreviewableFile(name: string): boolean {
  const cat = inferFileCategory(name)
  return cat === 'video' || cat === 'audio' || cat === 'image'
}

export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes) || bytes < 0) {
    return '0 B'
  }
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unitIdx = 0
  while (value >= 1024 && unitIdx < units.length - 1) {
    value /= 1024
    unitIdx += 1
  }
  return unitIdx === 0 ? `${Math.round(value)} B` : `${value.toFixed(1)} ${units[unitIdx]}`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return ''
  const total = Math.floor(seconds)
  const hrs = Math.floor(total / 3600)
  const mins = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (hrs > 0) {
    return `${hrs}小时${mins > 0 ? `${mins}分` : ''}`
  }
  if (mins > 0) {
    return `${mins}分${secs > 0 ? `${secs}秒` : ''}`
  }
  return `${secs}秒`
}

export function formatOffsetClock(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return '00:00'
  }
  const total = Math.floor(seconds)
  const hrs = Math.floor(total / 3600)
  const mins = Math.floor((total % 3600) / 60)
  const secs = total % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return hrs > 0 ? `${pad(hrs)}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`
}

export function formatDateTime(raw: string | null | undefined): string {
  if (!raw) return '—'
  const parsed = new Date(raw)
  if (Number.isNaN(parsed.getTime())) {
    return raw.replace('T', ' ').slice(0, 16)
  }
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
}

export function formatTimeRange(startAt: string | null | undefined, endAt: string | null | undefined): string {
  const start = (startAt ?? '').trim()
  const end = (endAt ?? '').trim()
  if (!start && !end) return '时间未标注'
  if (start && !end) return start
  if (!start && end) return end
  const startDate = start.slice(0, 10)
  const endDate = end.slice(0, 10)
  if (startDate === endDate && end.length > 11) {
    return `${start.slice(0, 16)} ~ ${end.slice(11, 16)}`
  }
  return `${start.slice(0, 16)} ~ ${end.slice(0, 16)}`
}

export function resourceKindLabel(kind: string): string {
  switch (kind) {
    case 'video':
      return '录播视频'
    case 'ppt':
      return '课堂课件'
    case 'transcript':
      return '课堂字幕'
    case 'audio':
      return '课程音频'
    case 'cover':
      return '封面图'
    default:
      return kind || '资源'
  }
}

export function resourceKindTone(
  kind: string,
): 'primary' | 'warning' | 'success' | 'neutral' {
  switch (kind) {
    case 'video':
      return 'primary'
    case 'ppt':
      return 'warning'
    case 'transcript':
      return 'success'
    default:
      return 'neutral'
  }
}

export function taskStatusLabel(status: string): string {
  switch (status) {
    case 'queued':
      return '排队中'
    case 'running':
      return '进行中'
    case 'succeeded':
      return '已完成'
    case 'failed':
      return '失败'
    case 'cancelled':
      return '已取消'
    default:
      return status
  }
}

export function taskStatusTone(
  status: string,
): 'primary' | 'success' | 'warning' | 'danger' | 'neutral' {
  switch (status) {
    case 'running':
      return 'primary'
    case 'queued':
      return 'warning'
    case 'succeeded':
      return 'success'
    case 'failed':
      return 'danger'
    default:
      return 'neutral'
  }
}
