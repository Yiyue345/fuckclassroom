import assert from 'node:assert/strict'
import test from 'node:test'
import { formatTermName } from '../src/utils/format.ts'

test('formatTermName separates compact GUET semester strings cleanly', () => {
  assert.equal(
    formatTermName({ name: '2026-20271', year: '2026-2027', season: '1' }),
    '2026-2027 第 1 学期',
  )
  assert.equal(
    formatTermName({ name: '2025-20263', year: '2025-2026', season: '3' }),
    '2025-2026 第 3 学期',
  )
  assert.equal(
    formatTermName({ name: '2026-2027-2', year: '', season: '' }),
    '2026-2027 第 2 学期',
  )
  assert.equal(
    formatTermName({ name: '20271', year: '', season: '' }),
    '2027 第 1 学期',
  )
  assert.equal(
    formatTermName({ name: '', year: '2026-2027', season: '1' }),
    '2026-2027 第 1 学期',
  )
  assert.equal(
    formatTermName({ name: 'Autumn', year: '2026', season: 'fall' }),
    'Autumn',
  )
  assert.equal(
    formatTermName({ name: '2026-2027 第 1 学期', year: '2026-2027', season: '1' }),
    '2026-2027 第 1 学期',
  )
})
