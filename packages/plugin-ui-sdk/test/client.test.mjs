import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { createPluginUiClient, hostConfigMessage, PluginApiError } from '../dist/index.js'

const pluginId = 'sample_plugin'
const viewId = 'a'.repeat(64)
const origin = 'http://127.0.0.1:9999'
const makeConfig = (overrides = {}) => ({
  pluginId, runtimeGeneration: 2, theme: 'dark', tokens: { '--bg': '#000' },
  scopedToken: 'scoped-secret', ...overrides,
})

function setup(t) {
  const props = new Map()
  const pending = new Map()
  let timerId = 0
  const view = Object.assign(new EventTarget(), {
    location: { href: origin + '/plugin-ui/' + pluginId + '/ui/index.html#child=' + viewId },
    setTimeout(callback) {
      pending.set(++timerId, callback)
      return timerId
    },
    clearTimeout(id) { pending.delete(id) },
  })
  const documentElement = {
    dataset: {},
    style: {
      setProperty: (name, value) => props.set(name, value),
      removeProperty: (name) => props.delete(name),
    },
  }
  const fakeGlobals = {
    window: { value: view }, document: { value: { documentElement } },
    CSS: { value: { supports: (_, value) => value.startsWith('#') } },
    localStorage: { get() { assert.fail('localStorage was accessed') } },
    sessionStorage: { get() { assert.fail('sessionStorage was accessed') } },
  }
  const previousGlobals = new Map()
  for (const [name, descriptor] of Object.entries(fakeGlobals)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name)
    previousGlobals.set(name, previous)
    Object.defineProperty(globalThis, name, { ...descriptor, configurable: true })
  }
  let config = makeConfig()
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ url, init })
    if (url.pathname.startsWith('/desktop-bridge/')) {
      return config === null ? Response.json({ detail: 'View revoked' }, { status: 403 }) : Response.json(config)
    }
    if (url.pathname.endsWith('/_rpc')) return Response.json({ ok: true, result: { done: true } })
    if (url.pathname === '/api/v1/media/sign') {
      return Response.json({ url: '/api/v1/media/stream/signed.token', expires_at: 123, content_type: 'video/mp4', size: 42 })
    }
    if (url.pathname.endsWith('/denied')) return Response.json({ detail: [{ msg: 'denied' }] }, { status: 422 })
    return Response.json({ path: url.pathname, search: url.search })
  })
  const client = createPluginUiClient()
  t.after(() => {
    client.destroy()
    for (const [name, previous] of previousGlobals) {
      if (previous) Object.defineProperty(globalThis, name, previous)
      else delete globalThis[name]
    }
  })
  return {
    client, view, props, documentElement, calls, pending,
    setConfig(value) { config = value },
    async refresh() {
      const [id, callback] = pending.entries().next().value
      pending.delete(id)
      await callback()
    },
    post(value, source = view, messageOrigin = origin) {
      // Node's MessageEvent accepts only MessagePort as source.
      const event = Object.assign(new Event('message'), { source, origin: messageOrigin, data: value })
      view.dispatchEvent(event)
    },
  }
}

test('limits bearer requests to the plugin and validates raw paths before URL normalization', async (t) => {
  const { client, calls } = setup(t)
  await Promise.all([client.init(), client.init()])
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url.pathname, '/desktop-bridge/plugins/' + pluginId)
  assert.equal(calls[0].init.headers.get('Authorization'), 'Bearer ' + viewId)
  for (const path of [
    '../x', 'nested/../ping', 'nested/%2e%2e/ping', 'nested/%252e%252e/ping', 'nested%2fping',
    '..\\x', '//elsewhere.invalid/x', 'https://elsewhere.invalid/api/v1/plugins/' + pluginId + '/ping',
    '/api/v1/plugins/other/ping', origin + '/api/v1/host/ping',
  ]) {
    await assert.rejects(client.apiFetch(path), TypeError, path)
  }
  assert.equal(calls.length, 1)
  const path = '/api/v1/plugins/' + pluginId + '/ping'
  assert.deepEqual(await client.apiFetch('ping?q=with%20spaces', {
    headers: { authorization: 'caller-token' }, credentials: 'include', redirect: 'follow',
  }), { path, search: '?q=with%20spaces' })
  assert.deepEqual(await client.apiFetch(origin + path), { path, search: '' })
  assert.equal(calls[1].init.headers.get('Authorization'), 'Bearer scoped-secret')
  assert.equal(calls[1].init.credentials, 'omit')
  assert.equal(calls[1].init.redirect, 'error')
  assert.throws(() => createPluginUiClient({ baseUrl: 'https://elsewhere.invalid' }), TypeError)
  assert.throws(() => createPluginUiClient({ pluginId: 'other' }), TypeError)
  await assert.rejects(client.apiFetch('denied'), (error) => {
    assert.ok(error instanceof PluginApiError)
    assert.equal(error.status, 422)
    assert.deepEqual(error.detail, [{ msg: 'denied' }])
    return true
  })
})

test('applies theme updates from the matching view and polling, then clears its token', async (t) => {
  const { client, props, documentElement, setConfig, refresh, post, pending } = setup(t)
  const themes = []
  const unsubscribe = client.onThemeChange((config) => themes.push(config))
  await client.init()
  assert.deepEqual(client.getIdentity(), { pluginId, runtimeGeneration: 2, theme: 'dark' })
  assert.equal(documentElement.dataset.theme, 'dark')
  assert.equal(props.get('--bg'), '#000')
  const message = hostConfigMessage({ pluginId, viewId }, makeConfig({
    theme: 'light', tokens: { '--text': '#333', '--primary': 'url(example)' }, scopedToken: 'ignored',
  }))
  post(message, null)
  post(message, window, 'https://elsewhere.invalid')
  post({ ...message, viewId: 'wrong' })
  assert.equal(themes.length, 1)
  post(message)
  assert.equal(documentElement.dataset.theme, 'light')
  assert.equal(props.has('--bg'), false)
  assert.equal(props.has('--primary'), false)
  assert.equal(props.get('--text'), '#333')
  assert.equal(client.getScopedToken(), 'scoped-secret')
  assert.deepEqual(themes.map((item) => item.theme), ['dark', 'light'])
  assert.equal('scopedToken' in themes[0], false)
  setConfig(makeConfig({ theme: 'light', tokens: { '--bg': '#fff' }, runtimeGeneration: 3, scopedToken: 'next-token' }))
  await refresh()
  assert.equal(themes.length, 3)
  assert.equal(props.get('--bg'), '#fff')
  assert.equal(client.getIdentity().runtimeGeneration, 3)
  assert.equal(client.getScopedToken(), 'next-token')
  unsubscribe()
  setConfig(makeConfig())
  await refresh()
  assert.equal(themes.length, 3)
  setConfig(null)
  await refresh()
  assert.equal(pending.size, 0)
  assert.equal(client.getScopedToken(), undefined)
  assert.equal(client.getIdentity(), undefined)
  await assert.rejects(client.apiFetch('ping'), /disconnected/)
})

test('uses the scoped bearer for RPC and returns a same-origin signed media URL', async (t) => {
  const { client, calls } = setup(t)
  await client.init()
  assert.deepEqual(await client.rpc('sample_plugin.ping'), { done: true })
  assert.equal(calls[1].url.pathname, '/api/v1/plugins/' + pluginId + '/_rpc')
  assert.equal(calls[1].init.method, 'POST')
  assert.deepEqual(JSON.parse(calls[1].init.body), { method: 'sample_plugin.ping', params: {} })
  const request = { root: 'outputs', path: 'clip.mp4', purpose: 'video' }
  assert.deepEqual(await client.signMedia(request), {
    url: '/api/v1/media/stream/signed.token', fullUrl: origin + '/api/v1/media/stream/signed.token',
    expiresAt: 123, contentType: 'video/mp4', size: 42,
  })
  assert.equal(calls[2].url.pathname, '/api/v1/media/sign')
  assert.equal(calls[2].init.method, 'POST')
  assert.deepEqual(JSON.parse(calls[2].init.body), request)
  assert.equal(calls[2].init.headers.get('authorization'), 'Bearer scoped-secret')
})

test('rejects RPC params that are not a JSON object before sending a request', async (t) => {
  const { client, calls } = setup(t)
  await client.init()
  for (const value of [null, [], 1, 'argument']) {
    await assert.rejects(client.rpc('sample_plugin.ping', value), TypeError)
  }
  assert.equal(calls.length, 1)
})

test('npm pack dry run includes only the distributable JavaScript, types, README and metadata', () => {
  const cache = mkdtempSync(join(tmpdir(), 'fc-plugin-sdk-npm-'))
  try {
    const args = ['pack', '--dry-run', '--json']
    const windows = process.platform === 'win32'
    const command = windows ? 'cmd.exe' : 'npm'
    const packages = JSON.parse(execFileSync(command, windows ? ['/d', '/c', 'npm', ...args] : args, {
      cwd: new URL('..', import.meta.url), encoding: 'utf-8', env: { ...process.env, npm_config_cache: cache },
    }))
    const pkg = Array.isArray(packages) ? packages[0] : packages['@fuckclassroom/plugin-ui-sdk']
    assert.equal(pkg.version, '1.0.0')
    assert.deepEqual(pkg.files.map((entry) => entry.path).sort(), [
      'README.md', 'dist/index.d.ts', 'dist/index.js', 'package.json',
    ])
  } finally {
    rmSync(cache, { recursive: true, force: true })
  }
})
