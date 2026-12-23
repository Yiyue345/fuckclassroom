import assert from 'node:assert/strict'
import test from 'node:test'
import { createCourseDetailLoader } from '../src/services/courseDetailLoader.ts'

const stale = { needs_refresh: true, lessons: [] }
const fresh = { needs_refresh: false, lessons: [{ id: '42' }] }

function setup(fetch) {
  const events = []
  const record = value => events.push(value)
  return { events, loader: createCourseDetailLoader(fetch, record, record, record) }
}

test('show cached lessons, revalidate once, and keep them on failure', async () => {
  const failure = new Error('offline')
  for (const result of [fresh, failure]) {
    const { events, loader } = setup(async (_, refresh) => {
      if (!refresh) return stale
      if (result === failure) throw failure
      return result
    })
    await loader.load('7', false)
    assert.deepEqual(events, [true, stale, result, false])
  }
})

test('switching courses discards late results and loading changes', async () => {
  const delayed = Promise.withResolvers()
  const { events, loader } = setup(async (id, refresh) =>
    id === '7' ? (refresh ? delayed.promise : stale) : fresh)
  const first = loader.load('7', false)
  await Promise.resolve()
  await loader.load('8', false)
  delayed.resolve(stale)
  await first
  assert.deepEqual(events, [true, stale, true, fresh, false])
})
