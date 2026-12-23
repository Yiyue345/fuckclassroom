export type SearchItemType = 'course' | 'slide' | 'note' | 'video' | 'task' | 'cmd'
export type SearchScope = 'all' | SearchItemType

export interface TypeMeta {
  readonly label: string
  readonly weight: number
  readonly prefixes: readonly string[]
}

export const SCOPE_ORDER: readonly SearchScope[] = [
  'all',
  'course',
  'slide',
  'note',
  'video',
  'task',
  'cmd',
]

export const TYPE_META: Readonly<Record<SearchScope, TypeMeta>> = {
  all:    { label: '全部', weight: 0,  prefixes: [] },
  course: { label: '课程', weight: 40, prefixes: ['课程', 'c', 'course'] },
  slide:  { label: '课件', weight: 24, prefixes: ['课件', 's', 'slide', 'ppt'] },
  note:   { label: '笔记', weight: 20, prefixes: ['笔记', 'n', 'note', 'md'] },
  video:  { label: '录像', weight: 16, prefixes: ['录像', 'v', 'video', 'mp4'] },
  task:   { label: '任务', weight: 14, prefixes: ['任务', 't', 'task'] },
  cmd:    { label: '功能', weight: 12, prefixes: ['功能', 'f', 'cmd', 'page'] },
}

export interface SearchItem {
  id: string
  type: SearchItemType
  title: string
  sub: string
  url: string
  live?: boolean
}

export interface VisitRecord {
  lastVisited: number
  visits: number
}

export type VisitHistory = Record<string, VisitRecord>

export interface StorageLike {
  getItem(key: string): string | null
  setItem(key: string, value: string): void
}

export interface ParsedSearchQuery {
  scope: SearchScope
  term: string
  detected: SearchItemType | null
}

export interface RankedSearchItem {
  item: SearchItem
  score: number
  lastVisited: number
  visits: number
}

export interface SearchRankResult extends ParsedSearchQuery {
  items: RankedSearchItem[]
}

export interface HighlightSegment {
  text: string
  hit: boolean
}

export const SEARCH_HISTORY_KEY = 'fc.search.history.v1'
const MAX_HISTORY_ENTRIES = 200

const PREFIX_LOOKUP: ReadonlyMap<string, SearchItemType> = (() => {
  const map = new Map<string, SearchItemType>()
  for (const scope of SCOPE_ORDER) {
    if (scope === 'all') continue
    for (const prefix of TYPE_META[scope].prefixes) {
      map.set(prefix.toLowerCase(), scope)
    }
  }
  return map
})()

const PREFIX_RE = /^\s*([a-zA-Z0-9\u4e00-\u9fa5]+)\s*[:：]\s*(.*)$/

const SLIDE_EXTS = new Set(['ppt', 'pptx', 'pdf', 'key', 'pptm', 'odp'])
const NOTE_EXTS = new Set(['md', 'txt', 'docx', 'doc', 'rtf', 'srt', 'vtt'])
const VIDEO_EXTS = new Set(['mp4', 'mkv', 'mov', 'webm', 'm4a', 'mp3', 'wav', 'flac', 'avi', 'flv', 'ts'])
const IGNORED_EXTS = new Set(['part', 'tmp', 'temp', 'crdownload', 'download', 'swp', 'bak', 'lock', 'log', 'ini', 'db', 'sqlite'])

export function classifyDownloadFile(filename: string): 'slide' | 'note' | 'video' | null {
  const trimmed = filename.trim()
  if (!trimmed) return null
  const lower = trimmed.toLowerCase()
  if (lower.startsWith('.') || lower === 'thumbs.db' || lower === 'desktop.ini') return null
  const dot = lower.lastIndexOf('.')
  if (dot <= 0 || dot === lower.length - 1) return null
  const ext = lower.slice(dot + 1)
  if (IGNORED_EXTS.has(ext)) return null
  if (SLIDE_EXTS.has(ext)) return 'slide'
  if (NOTE_EXTS.has(ext)) return 'note'
  if (VIDEO_EXTS.has(ext)) return 'video'
  return 'slide'
}

export function parseSearchQuery(raw: string, explicitScope: SearchScope = 'all'): ParsedSearchQuery {
  const match = PREFIX_RE.exec(raw)
  if (match) {
    const detected = PREFIX_LOOKUP.get(match[1].toLowerCase())
    if (detected) {
      return {
        scope: detected,
        term: match[2].trim(),
        detected,
      }
    }
  }
  return {
    scope: explicitScope || 'all',
    term: raw.trim(),
    detected: null,
  }
}

export function stripSearchPrefix(raw: string): string {
  const parsed = parseSearchQuery(raw, 'all')
  return parsed.detected ? parsed.term : raw
}

function defaultStorage(): StorageLike | null {
  try {
    if (typeof globalThis !== 'undefined' && 'localStorage' in globalThis && globalThis.localStorage) {
      return globalThis.localStorage
    }
  } catch {
    // Ignore restricted storage access.
  }
  return null
}

export function loadVisitHistory(storage: StorageLike | null | undefined = defaultStorage()): VisitHistory {
  if (!storage) return {}
  try {
    const raw = storage.getItem(SEARCH_HISTORY_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const history: VisitHistory = {}
    for (const [id, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (!value || typeof value !== 'object') continue
      const record = value as Record<string, unknown>
      const lastVisited = typeof record.lastVisited === 'number' && Number.isFinite(record.lastVisited) && record.lastVisited > 0
        ? record.lastVisited
        : 0
      const visits = typeof record.visits === 'number' && Number.isFinite(record.visits) && record.visits > 0
        ? Math.floor(record.visits)
        : 0
      if (lastVisited > 0 && visits > 0) {
        history[id] = { lastVisited, visits }
      }
    }
    return history
  } catch {
    return {}
  }
}

export function saveVisitHistory(
  history: VisitHistory,
  storage: StorageLike | null | undefined = defaultStorage(),
): void {
  if (!storage) return
  try {
    const entries = Object.entries(history)
      .filter(([, rec]) => rec.lastVisited > 0 && rec.visits > 0)
      .sort((a, b) => b[1].lastVisited - a[1].lastVisited)
      .slice(0, MAX_HISTORY_ENTRIES)
    storage.setItem(SEARCH_HISTORY_KEY, JSON.stringify(Object.fromEntries(entries)))
  } catch {
    // Ignore storage quota / privacy errors.
  }
}

export function recordSearchVisit(
  itemId: string,
  now = Date.now(),
  storage: StorageLike | null | undefined = defaultStorage(),
): VisitHistory {
  const current = loadVisitHistory(storage)
  const prev = current[itemId]
  const next: VisitHistory = {
    ...current,
    [itemId]: {
      lastVisited: now,
      visits: (prev?.visits ?? 0) + 1,
    },
  }
  const entries = Object.entries(next)
    .sort((a, b) => b[1].lastVisited - a[1].lastVisited)
    .slice(0, MAX_HISTORY_ENTRIES)
  const trimmed: VisitHistory = Object.fromEntries(entries)
  saveVisitHistory(trimmed, storage)
  return trimmed
}

export function scoreSearchItem(
  item: SearchItem,
  term: string,
  visit?: VisitRecord,
  now = Date.now(),
): number {
  const base = TYPE_META[item.type].weight
  const liveBoost = item.live ? 18 : 0
  const freqBoost = Math.min(20, (visit?.visits ?? 0) * 2.5)

  let recencyBoost = 0
  if (visit && visit.lastVisited > 0) {
    const mins = Math.max(0, (now - visit.lastVisited) / 60000)
    if (mins < 2) recencyBoost = 35
    else if (mins < 30) recencyBoost = 24
    else if (mins < 120) recencyBoost = 15
    else if (mins < 1440) recencyBoost = 8
    else recencyBoost = 3
  }

  let matchBoost = 0
  if (term) {
    const q = term.toLowerCase()
    const title = item.title.toLowerCase()
    const sub = item.sub.toLowerCase()
    const typeLabel = TYPE_META[item.type].label.toLowerCase()
    if (title.startsWith(q)) matchBoost = 30
    else if (title.includes(q)) matchBoost = 16
    else if (sub.includes(q)) matchBoost = 8
    else if (typeLabel.includes(q) || (item.live && '直播'.includes(q))) matchBoost = 6
    else return -1
  }

  return Math.round(base + liveBoost + freqBoost + recencyBoost + matchBoost)
}

export function rankSearchItems(
  items: readonly SearchItem[],
  rawQuery: string,
  explicitScope: SearchScope = 'all',
  history: VisitHistory = {},
  now = Date.now(),
  limit = 80,
): SearchRankResult {
  const parsed = parseSearchQuery(rawQuery, explicitScope)
  const scored: RankedSearchItem[] = []

  for (const item of items) {
    if (parsed.scope !== 'all' && item.type !== parsed.scope) continue
    const visit = history[item.id]
    const score = scoreSearchItem(item, parsed.term, visit, now)
    if (score < 0) continue
    scored.push({
      item,
      score,
      lastVisited: visit?.lastVisited ?? 0,
      visits: visit?.visits ?? 0,
    })
  }

  scored.sort(
    (a, b) =>
      b.score - a.score ||
      b.lastVisited - a.lastVisited ||
      a.item.title.localeCompare(b.item.title, 'zh-CN'),
  )

  return {
    ...parsed,
    items: scored.slice(0, limit),
  }
}

export function splitHighlight(text: string, term: string): HighlightSegment[] {
  if (!text) return []
  const q = term.trim()
  if (!q) return [{ text, hit: false }]
  const idx = text.toLowerCase().indexOf(q.toLowerCase())
  if (idx < 0) return [{ text, hit: false }]
  const segments: HighlightSegment[] = []
  if (idx > 0) segments.push({ text: text.slice(0, idx), hit: false })
  segments.push({ text: text.slice(idx, idx + q.length), hit: true })
  if (idx + q.length < text.length) segments.push({ text: text.slice(idx + q.length), hit: false })
  return segments
}

export function formatRelativeTime(ts: number, now = Date.now()): string {
  if (!ts || ts <= 0) return ''
  const diffSec = Math.max(0, (now - ts) / 1000)
  if (diffSec < 60) return '刚刚'
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`
  return `${Math.floor(diffSec / 86400)} 天前`
}

export function formatFileSize(bytes?: number | null): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes <= 0) return ''
  const units = ['B', 'KB', 'MB', 'GB']
  let size = bytes
  let idx = 0
  while (size >= 1024 && idx < units.length - 1) {
    size /= 1024
    idx += 1
  }
  return `${size >= 100 || idx === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[idx]}`
}
