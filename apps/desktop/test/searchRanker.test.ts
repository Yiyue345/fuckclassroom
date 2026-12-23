import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  SEARCH_HISTORY_KEY,
  classifyDownloadFile,
  formatRelativeTime,
  loadVisitHistory,
  parseSearchQuery,
  rankSearchItems,
  recordSearchVisit,
  scoreSearchItem,
  splitHighlight,
  stripSearchPrefix,
  type SearchItem,
  type StorageLike,
} from '../src/searchRanker.ts'

function createMemoryStorage(): StorageLike & { store: Map<string, string> } {
  const store = new Map<string, string>()
  return {
    store,
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => {
      store.set(key, value)
    },
  }
}

const SAMPLE_ITEMS: SearchItem[] = [
  { id: 'course:os', type: 'course', title: '操作系统原理', sub: '林致远 · 14 讲', url: '/plugin/classroom?course_id=os', live: false },
  { id: 'course:net', type: 'course', title: '计算机网络', sub: '周明 · 12 讲', url: '/plugin/classroom?course_id=net', live: true },
  { id: 'slide:os', type: 'slide', title: '操作系统原理_第14讲_死锁.pptx', sub: '操作系统原理 · 第14讲', url: '/plugin/classroom?tab=downloads&q=os' },
  { id: 'note:os', type: 'note', title: '操作系统原理_笔记.md', sub: '操作系统原理', url: '/plugin/classroom?tab=downloads&q=note' },
  { id: 'video:os', type: 'video', title: '操作系统原理_第13讲.mp4', sub: '操作系统原理', url: '/plugin/classroom?tab=downloads&q=video' },
  { id: 'task:os', type: 'task', title: '操作系统原理转写任务', sub: '进行中 · 60%', url: '/tasks' },
  { id: 'cmd:settings', type: 'cmd', title: '设置', sub: '', url: '/settings' },
]

describe('parseSearchQuery & stripSearchPrefix', () => {
  it('parses half-width and full-width prefixes across all types', () => {
    assert.deepEqual(parseSearchQuery('课程:操作系统'), { scope: 'course', term: '操作系统', detected: 'course' })
    assert.deepEqual(parseSearchQuery('课程：操作系统'), { scope: 'course', term: '操作系统', detected: 'course' })
    assert.deepEqual(parseSearchQuery('c: os'), { scope: 'course', term: 'os', detected: 'course' })
    assert.deepEqual(parseSearchQuery('course:net'), { scope: 'course', term: 'net', detected: 'course' })
    assert.deepEqual(parseSearchQuery('课件:死锁'), { scope: 'slide', term: '死锁', detected: 'slide' })
    assert.deepEqual(parseSearchQuery('ppt:死锁'), { scope: 'slide', term: '死锁', detected: 'slide' })
    assert.deepEqual(parseSearchQuery('s：进程'), { scope: 'slide', term: '进程', detected: 'slide' })
    assert.deepEqual(parseSearchQuery('笔记:内存'), { scope: 'note', term: '内存', detected: 'note' })
    assert.deepEqual(parseSearchQuery('md: 笔记'), { scope: 'note', term: '笔记', detected: 'note' })
    assert.deepEqual(parseSearchQuery('录像:第1讲'), { scope: 'video', term: '第1讲', detected: 'video' })
    assert.deepEqual(parseSearchQuery('mp4:lecture'), { scope: 'video', term: 'lecture', detected: 'video' })
    assert.deepEqual(parseSearchQuery('任务:转写'), { scope: 'task', term: '转写', detected: 'task' })
    assert.deepEqual(parseSearchQuery('t:sync'), { scope: 'task', term: 'sync', detected: 'task' })
    assert.deepEqual(parseSearchQuery('功能:设置'), { scope: 'cmd', term: '设置', detected: 'cmd' })
    assert.deepEqual(parseSearchQuery('page:about'), { scope: 'cmd', term: 'about', detected: 'cmd' })
  })

  it('overrides explicit scope when prefix is typed and falls back when unknown', () => {
    assert.deepEqual(parseSearchQuery('课件:死锁', 'course'), { scope: 'slide', term: '死锁', detected: 'slide' })
    assert.deepEqual(parseSearchQuery('unknown:foo', 'note'), { scope: 'note', term: 'unknown:foo', detected: null })
    assert.equal(stripSearchPrefix('课件：死锁'), '死锁')
    assert.equal(stripSearchPrefix('普通查询'), '普通查询')
  })
})

describe('classifyDownloadFile', () => {
  it('classifies slides, notes, videos and skips temp files', () => {
    assert.equal(classifyDownloadFile('lecture.pptx'), 'slide')
    assert.equal(classifyDownloadFile('Chapter1.PDF'), 'slide')
    assert.equal(classifyDownloadFile('deck.key'), 'slide')
    assert.equal(classifyDownloadFile('summary.md'), 'note')
    assert.equal(classifyDownloadFile('transcript.txt'), 'note')
    assert.equal(classifyDownloadFile('notes.docx'), 'note')
    assert.equal(classifyDownloadFile('recording.mp4'), 'video')
    assert.equal(classifyDownloadFile('clip.mkv'), 'video')
    assert.equal(classifyDownloadFile('audio.m4a'), 'video')
    assert.equal(classifyDownloadFile('audio.mp3'), 'video')
    assert.equal(classifyDownloadFile('video.mp4.part'), null)
    assert.equal(classifyDownloadFile('download.tmp'), null)
    assert.equal(classifyDownloadFile('.DS_Store'), null)
  })
})

describe('priority ranking, recency and frequency boost', () => {
  const now = 1_700_000_000_000

  it('orders course > slide > note > video > task on equal query match', () => {
    const result = rankSearchItems(SAMPLE_ITEMS, '操作系统原理', 'all', {}, now)
    assert.deepEqual(
      result.items.map((entry) => entry.item.type),
      ['course', 'slide', 'note', 'video', 'task'],
    )
  })

  it('surfaces live courses and recently opened items on empty query', () => {
    const emptyDefault = rankSearchItems(SAMPLE_ITEMS, '', 'all', {}, now)
    assert.equal(emptyDefault.items[0]?.item.id, 'course:net')
    assert.equal(emptyDefault.items[1]?.item.id, 'course:os')
    assert.equal(emptyDefault.items[2]?.item.id, 'slide:os')

    const storage = createMemoryStorage()
    recordSearchVisit('note:os', now - 30_000, storage)
    const history = loadVisitHistory(storage)
    const boosted = rankSearchItems(SAMPLE_ITEMS, '', 'all', history, now)
    assert.equal(boosted.items[0]?.item.id, 'note:os')
    assert.equal(boosted.items[1]?.item.id, 'course:net')
  })

  it('applies recency tiers and caps frequency boost at 20', () => {
    const item = SAMPLE_ITEMS[6]
    assert.equal(scoreSearchItem(item, '', { lastVisited: now - 60_000, visits: 1 }, now), Math.round(12 + 35 + 2.5))
    assert.equal(scoreSearchItem(item, '', { lastVisited: now - 10 * 60_000, visits: 1 }, now), Math.round(12 + 24 + 2.5))
    assert.equal(scoreSearchItem(item, '', { lastVisited: now - 60 * 60_000, visits: 1 }, now), Math.round(12 + 15 + 2.5))
    assert.equal(scoreSearchItem(item, '', { lastVisited: now - 5 * 3600_000, visits: 1 }, now), Math.round(12 + 8 + 2.5))
    assert.equal(scoreSearchItem(item, '', { lastVisited: now - 3 * 86400_000, visits: 20 }, now), 12 + 3 + 20)
  })

  it('filters cleanly by typed prefix scope', () => {
    const result = rankSearchItems(SAMPLE_ITEMS, '课件:操作系统', 'all', {}, now)
    assert.equal(result.scope, 'slide')
    assert.equal(result.detected, 'slide')
    assert.deepEqual(result.items.map((x) => x.item.id), ['slide:os'])
  })

  it('caps visit history at 200 entries and survives broken storage', () => {
    const storage = createMemoryStorage()
    for (let i = 0; i < 210; i++) {
      recordSearchVisit(`item:${i}`, now + i * 1000, storage)
    }
    const loaded = loadVisitHistory(storage)
    assert.equal(Object.keys(loaded).length, 200)
    assert.equal('item:0' in loaded, false)
    assert.equal('item:209' in loaded, true)

    const throwingStorage: StorageLike = {
      getItem: () => { throw new Error('blocked') },
      setItem: () => { throw new Error('quota') },
    }
    assert.deepEqual(loadVisitHistory(throwingStorage), {})
    const updated = recordSearchVisit('course:os', now, throwingStorage)
    assert.equal(updated['course:os']?.visits, 1)

    storage.store.set(SEARCH_HISTORY_KEY, '{broken json')
    assert.deepEqual(loadVisitHistory(storage), {})
  })
})

describe('splitHighlight & formatRelativeTime', () => {
  it('highlights case-insensitively without mutating original casing', () => {
    assert.deepEqual(splitHighlight('TCP拥塞控制.pptx', 'tcp'), [
      { text: 'TCP', hit: true },
      { text: '拥塞控制.pptx', hit: false },
    ])
    assert.deepEqual(splitHighlight('操作系统原理', '系统'), [
      { text: '操作', hit: false },
      { text: '系统', hit: true },
      { text: '原理', hit: false },
    ])
  })

  it('formats relative timestamps concisely', () => {
    const now = 1_700_000_000_000
    assert.equal(formatRelativeTime(now - 20_000, now), '刚刚')
    assert.equal(formatRelativeTime(now - 5 * 60_000, now), '5 分钟前')
    assert.equal(formatRelativeTime(now - 3 * 3600_000, now), '3 小时前')
    assert.equal(formatRelativeTime(now - 2 * 86400_000, now), '2 天前')
  })
})
