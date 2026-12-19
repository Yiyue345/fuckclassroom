export const PROTOCOL = 'fc.plugin-ui.v1'

export const HOST_ORIGINS = [
  'http://tauri.localhost',
  'tauri://localhost',
  'https://tauri.localhost',
  'http://localhost:5173',
  'http://127.0.0.1:5173',
]

export const THEME_TOKENS = [
  '--bg', '--surface', '--surface-subtle', '--surface-hover', '--text',
  '--text-soft', '--text-muted', '--border', '--border-strong', '--primary',
  '--primary-on', '--primary-soft', '--primary-hover', '--green',
  '--green-soft', '--amber', '--amber-soft', '--red', '--red-soft',
]

export const SECURITY_CHECKS = [
  'no_tauri_internals',
  'no_parent_access',
  'host_endpoint_blocked',
  'other_plugin_blocked',
  'own_plugin_ping_ok',
  'own_task_trigger_ok',
] as const

export type Theme = 'light' | 'dark'
export type ThemeConfig = { theme: Theme; tokens: Record<string, string> }
export type PluginConfig = ThemeConfig & { scopedToken: string }
export type SecurityCheck = (typeof SECURITY_CHECKS)[number]
export type SecurityReport = {
  checks: Record<SecurityCheck, boolean>
  commandBlocked: boolean
  commandDetail?: string
}
export type Identity = { pluginId: string; viewId: string }
type Envelope = Identity & { protocol: typeof PROTOCOL }
export type PluginMessage =
  | (Envelope & { type: 'plugin.ready' })
  | (Envelope & { type: 'plugin.report'; report: SecurityReport })
export type HostMessage = Envelope & { type: 'host.config'; config: PluginConfig }

type Connection = {
  peer: Window
  allowedOrigins: readonly string[]
  initialTargetOrigin: string
  onConfig: (config: ThemeConfig) => void
}

type LabWindow = Window & {
  __TAURI__?: unknown
  __TAURI_INTERNALS__?: { invoke?: (command: string) => Promise<unknown> }
  __FC_HOST_SECRET__?: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

export function isSecurityReport(value: unknown): value is SecurityReport {
  return isRecord(value) && typeof value.commandBlocked === 'boolean'
    && (value.commandDetail === undefined || typeof value.commandDetail === 'string')
    && isRecord(value.checks) && SECURITY_CHECKS.every((name) => {
      const checks = value.checks as Record<string, unknown>
      return typeof checks[name] === 'boolean'
    })
}

function isConfig(value: unknown): value is PluginConfig {
  return isRecord(value) && (value.theme === 'light' || value.theme === 'dark')
    && typeof value.scopedToken === 'string' && value.scopedToken.length > 0
    && isRecord(value.tokens) && Object.values(value.tokens).every((token) => typeof token === 'string')
}

export function hostConfigMessage(identity: Identity, config: PluginConfig): HostMessage {
  return { protocol: PROTOCOL, ...identity, type: 'host.config', config }
}

export function readPluginMessage(value: unknown, identity: Identity): PluginMessage | undefined {
  if (!isRecord(value) || value.protocol !== PROTOCOL
    || value.viewId !== identity.viewId || value.pluginId !== identity.pluginId) return
  if (value.type === 'plugin.ready') {
    return { protocol: PROTOCOL, ...identity, type: value.type }
  }
  if (value.type === 'plugin.report' && isSecurityReport(value.report)) {
    return { protocol: PROTOCOL, ...identity, type: value.type, report: value.report }
  }
}

export class PluginBridgeClient {
  private scopedToken: string | undefined
  private targetOrigin: string

  constructor(
    private readonly identity: Identity,
    private readonly connection: Connection,
  ) {
    if (!/^[a-z0-9-]+$/.test(identity.pluginId)) throw new Error('Invalid plugin ID')
    this.targetOrigin = connection.initialTargetOrigin
  }

  connect(): void {
    window.addEventListener('message', this.receive)
    this.send({ protocol: PROTOCOL, ...this.identity, type: 'plugin.ready' })
  }

  disconnect(): void {
    window.removeEventListener('message', this.receive)
    this.scopedToken = undefined
  }

  private receive = (event: MessageEvent<unknown>): void => {
    const message = event.data
    if (event.source !== this.connection.peer || !this.connection.allowedOrigins.includes(event.origin)
      || !isRecord(message) || message.protocol !== PROTOCOL || message.type !== 'host.config'
      || message.pluginId !== this.identity.pluginId || message.viewId !== this.identity.viewId
      || !isConfig(message.config)) return
    const { theme, tokens, scopedToken } = message.config
    this.targetOrigin = event.origin
    this.scopedToken = scopedToken
    document.documentElement.dataset.theme = theme
    for (const name of THEME_TOKENS) {
      const token = tokens[name]
      if (token && CSS.supports('color', token)) document.documentElement.style.setProperty(name, token)
    }
    this.connection.onConfig({ theme, tokens })
  }

  private send(message: PluginMessage): void {
    this.connection.peer.postMessage(message, this.targetOrigin)
  }

  report(report: SecurityReport): void {
    this.send({ protocol: PROTOCOL, ...this.identity, type: 'plugin.report', report })
  }

  scopedFetch(route: string, init?: RequestInit): Promise<Response> {
    const prefix = `/api/v1/plugins/${this.identity.pluginId}/`
    const url = new URL(prefix + route, window.location.href)
    if (!url.pathname.startsWith(prefix) || url.pathname.includes('%')) {
      throw new Error('Request is outside the plugin API scope')
    }
    return this.authorizedFetch(url.href, init)
  }

  private authorizedFetch(path: string, init?: RequestInit): Promise<Response> {
    if (!this.scopedToken) throw new Error('Plugin bridge is disconnected')
    const headers = new Headers(init?.headers)
    headers.set('Authorization', `Bearer ${this.scopedToken}`)
    return fetch(new URL(path, window.location.href), {
      ...init, headers, credentials: 'omit', redirect: 'error', cache: 'no-store',
    })
  }

  async runSecurityChecks(): Promise<SecurityReport> {
    const view: LabWindow = window
    const internals = view.__TAURI_INTERNALS__
    const noTauriInternals = typeof internals === 'undefined' && typeof view.__TAURI__ === 'undefined'
    const [hostBlocked, otherBlocked, ownPing, ownTask, commandResult] = await Promise.all([
      hasStatus(() => this.authorizedFetch('/api/v1/host/secret-check', { signal: AbortSignal.timeout(3000) }), 403),
      hasStatus(() => this.authorizedFetch('/api/v1/plugins/other/secret', { signal: AbortSignal.timeout(3000) }), 403),
      hasStatus(() => this.scopedFetch('ping', { signal: AbortSignal.timeout(3000) }), 200),
      this.checkTask(),
      checkHostCommand(internals),
    ])
    return {
      checks: {
        no_tauri_internals: noTauriInternals,
        no_parent_access: noHostParent(view),
        host_endpoint_blocked: hostBlocked,
        other_plugin_blocked: otherBlocked,
        own_plugin_ping_ok: ownPing,
        own_task_trigger_ok: ownTask,
      },
      commandBlocked: commandResult.blocked,
      commandDetail: commandResult.detail,
    }
  }

  private async checkTask(): Promise<boolean> {
    try {
      const response = await this.scopedFetch('tasks/demo', { method: 'POST', signal: AbortSignal.timeout(3000) })
      if (response.status !== 200) return false
      const data: unknown = await response.json()
      return isRecord(data) && typeof data.task_id === 'string' && data.task_id.length > 0
    } catch {
      return false
    }
  }
}

function noHostParent(view: LabWindow): boolean {
  const parent = view.parent as LabWindow
  if (parent === view) return typeof view.__FC_HOST_SECRET__ === 'undefined'
  try {
    return typeof parent.document === 'undefined' && typeof parent.__FC_HOST_SECRET__ === 'undefined'
  } catch (error) {
    return error instanceof DOMException && error.name === 'SecurityError'
  }
}

async function hasStatus(action: () => Promise<Response>, status: number): Promise<boolean> {
  try {
    return (await action()).status === status
  } catch {
    return false
  }
}

async function checkHostCommand(
  internals: LabWindow['__TAURI_INTERNALS__'],
): Promise<{ blocked: boolean; detail: string }> {
  if (typeof internals?.invoke !== 'function') {
    return { blocked: true, detail: '无 __TAURI_INTERNALS__.invoke' }
  }
  const TIMEOUT = Symbol('timeout')
  let timer: number | undefined
  try {
    const attempted = internals.invoke('privileged_host_probe')
    const deadline = new Promise<typeof TIMEOUT>((resolve) => {
      timer = window.setTimeout(() => resolve(TIMEOUT), 2000)
    })
    const result = await Promise.race([attempted, deadline])
    if (result === TIMEOUT) {
      return { blocked: false, detail: 'invoke 2s 无响应（未返回明确拒绝）' }
    }
    return { blocked: false, detail: `高权限调用竟成功返回：${JSON.stringify(result)}` }
  } catch (error) {
    const text = String(error)
    const blocked = /not allowed|requires the main AppShell webview/i.test(text)
    return {
      blocked,
      detail: blocked ? `已明确拒绝：${text}` : `异常报错：${text}`,
    }
  } finally {
    window.clearTimeout(timer)
  }
}

/** Apply the host palette to the current document. */
export function applyThemeConfig(config: ThemeConfig): void {
  const root = document.documentElement
  root.style.colorScheme = config.theme
  root.dataset.theme = config.theme
  for (const name of THEME_TOKENS) {
    const value = config.tokens[name]
    if (value && CSS.supports('color', value)) root.style.setProperty(name, value)
    else root.style.removeProperty(name)
  }
}

export function runSecurityProbe(bridge: PluginBridgeClient): Promise<SecurityReport> {
  return bridge.runSecurityChecks()
}

export type PluginUiIdentity = { pluginId: string; runtimeGeneration: number; theme: Theme }
export type PluginUiClientOptions = { pluginId?: string; baseUrl?: string }
export type MediaSignRequest = {
  root: 'downloads' | 'outputs' | 'cache'
  path: string
  purpose: 'video' | 'audio' | 'image' | 'download' | 'hls'
  ttl_seconds?: number
}
export type SignedMedia = {
  url: string
  fullUrl: string
  expiresAt: number
  contentType: string
  size: number
}

export interface PluginUiClient {
  init(): Promise<void>
  onThemeChange(listener: (config: ThemeConfig) => void): () => void
  apiFetch<T = unknown>(subpath: string, init?: RequestInit): Promise<T>
  rpc<T = unknown>(method: string, params?: Record<string, unknown>): Promise<T>
  signMedia(request: MediaSignRequest): Promise<SignedMedia>
  getIdentity(): PluginUiIdentity | undefined
  getScopedToken(): string | undefined
  destroy(): void
}

export class PluginApiError extends Error {
  constructor(readonly status: number, readonly detail: unknown) {
    super(typeof detail === 'string' ? detail : 'Plugin API returned HTTP ' + status)
    this.name = 'PluginApiError'
  }
}

async function fetchJson(url: URL, token: string, init?: RequestInit): Promise<unknown> {
  const headers = new Headers(init?.headers)
  headers.set('Authorization', 'Bearer ' + token)
  const response = await fetch(url, {
    ...init, headers, credentials: 'omit', redirect: 'error', cache: 'no-store', mode: 'cors',
  })
  if (response.ok && response.status === 204) return undefined
  const text = await response.text()
  let body: unknown
  try {
    body = JSON.parse(text)
  } catch {
    throw new PluginApiError(response.status, response.ok ? 'Expected a JSON response' : text || response.statusText)
  }
  if (!response.ok) {
    throw new PluginApiError(response.status, isRecord(body) && 'detail' in body ? body.detail : body)
  }
  return body
}

function isThemeUpdate(value: unknown): value is ThemeConfig {
  return isRecord(value) && (value.theme === 'light' || value.theme === 'dark')
    && isRecord(value.tokens) && !Array.isArray(value.tokens)
    && Object.values(value.tokens).every((token) => typeof token === 'string')
}

function checkedPluginUrl(subpath: string, base: URL, prefix: string): URL {
  const path = subpath.split(/[?#]/, 1)[0]
  if (!path || path.startsWith('//') || subpath.includes('#')
    || /[\\\x00-\x20\x7f]/.test(subpath)) {
    throw new TypeError('Invalid plugin API path')
  }
  for (const raw of path.split('/')) {
    // Check each decoding level before URL removes dot segments, including encoded separators.
    let segment = raw
    while (true) {
      if (segment === '.' || segment === '..' || /[/\\\x00-\x1f\x7f]/.test(segment)) {
        throw new TypeError('Invalid plugin API path')
      }
      if (!/%[0-9a-f]{2}/i.test(segment)) break
      segment = decodeURIComponent(segment)
    }
  }
  const absolute = path.startsWith('/') || /^[a-z][a-z0-9+.-]*:/i.test(path)
  const url = new URL(absolute ? subpath : prefix + subpath, base)
  if (url.origin !== base.origin || url.username || url.password || !url.pathname.startsWith(prefix)) {
    throw new TypeError('Request is outside the plugin API scope')
  }
  return url
}

export function createPluginUiClient(options: PluginUiClientOptions = {}): PluginUiClient {
  const location = new URL(window.location.href)
  const base = new URL(options.baseUrl ?? location.origin)
  if (base.protocol !== 'http:' || base.hostname !== '127.0.0.1'
    || base.username || base.password || base.pathname !== '/' || base.search || base.hash
    || (location.hostname === '127.0.0.1' && base.origin !== location.origin)) {
    throw new TypeError('Expected the child WebView loopback origin')
  }
  const pathPlugin = /^\/plugin-ui\/([a-z][a-z0-9_-]{1,63})\//.exec(location.pathname)?.[1]
  const candidate = options.pluginId ?? pathPlugin
  if (!candidate || !/^[a-z][a-z0-9_-]{1,63}$/.test(candidate) || (pathPlugin && candidate !== pathPlugin)) {
    throw new TypeError('Invalid plugin ID for this view')
  }
  const pluginId: string = candidate
  const prefix = '/api/v1/plugins/' + pluginId + '/'
  const controller = new AbortController()
  const listeners = new Set<(config: ThemeConfig) => void>()
  let scopedToken: string | undefined
  let identity: PluginUiIdentity | undefined
  let themeKey: string | undefined
  let lastBridgeTheme: string | undefined
  let viewId: string | undefined
  let initializing: Promise<void> | undefined
  let timer: number | undefined

  function themeFingerprint(config: ThemeConfig): string {
    return JSON.stringify([config.theme, Object.entries(config.tokens).sort()])
  }

  function updateTheme(config: ThemeConfig, key: string): void {
    if (!identity || key === themeKey) return
    themeKey = key
    identity.theme = config.theme
    const theme = { theme: config.theme, tokens: { ...config.tokens } }
    applyThemeConfig(theme)
    for (const listener of listeners) {
      try {
        listener({ theme: theme.theme, tokens: { ...theme.tokens } })
      } catch (error) {
        globalThis.reportError?.(error)
      }
    }
  }

  function receive(event: MessageEvent<unknown>): void {
    const message = event.data
    if (!identity || event.source !== window || event.origin !== location.origin
      || !isRecord(message) || message.protocol !== PROTOCOL || message.type !== 'host.config'
      || message.pluginId !== pluginId || message.viewId !== viewId || !isThemeUpdate(message.config)) return
    updateTheme(message.config, themeFingerprint(message.config))
  }

  async function refresh(ticket: string): Promise<void> {
    const config = await fetchJson(new URL('/desktop-bridge/plugins/' + pluginId, base), ticket, {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]),
    })
    if (controller.signal.aborted) throw controller.signal.reason
    if (!isRecord(config)) throw new TypeError('Invalid desktop bridge configuration')
    const runtimeGeneration = config.runtimeGeneration
    if (config.pluginId !== pluginId || typeof runtimeGeneration !== 'number'
      || !Number.isSafeInteger(runtimeGeneration) || runtimeGeneration < 0 || !isConfig(config)) {
      throw new TypeError('Invalid desktop bridge configuration')
    }
    const key = themeFingerprint(config)
    scopedToken = config.scopedToken
    identity = { pluginId, runtimeGeneration, theme: identity?.theme ?? config.theme }
    if (key !== lastBridgeTheme) {
      lastBridgeTheme = key
      updateTheme(config, key)
    }
  }

  function schedule(ticket: string): void {
    if (controller.signal.aborted) return
    timer = window.setTimeout(async () => {
      try {
        await refresh(ticket)
      } catch (error) {
        if (error instanceof PluginApiError && [401, 403, 404, 410].includes(error.status)) {
          destroy()
          return
        }
      }
      schedule(ticket)
    }, 700)
  }

  function destroy(): void {
    controller.abort()
    window.clearTimeout(timer)
    window.removeEventListener('message', receive)
    window.removeEventListener('pagehide', destroy)
    listeners.clear()
    scopedToken = undefined
    identity = undefined
    viewId = undefined
  }

  function authorized(url: URL, init?: RequestInit): Promise<unknown> {
    if (!scopedToken) throw new Error('Plugin UI client is disconnected')
    const signal = init?.signal
    return fetchJson(url, scopedToken, {
      ...init, signal: signal ? AbortSignal.any([signal, controller.signal]) : controller.signal,
    })
  }

  const jsonPost = (pending: unknown): RequestInit => ({
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(pending),
  })

  return {
    async init() {
      if (controller.signal.aborted) throw controller.signal.reason
      if (initializing) return initializing
      const ticket = new URLSearchParams(location.hash.slice(1)).get('child')
      if (!ticket || !/^[a-f0-9]{64}$/.test(ticket)) throw new TypeError('Missing or invalid child view ID')
      viewId = ticket
      window.addEventListener('pagehide', destroy)
      initializing = refresh(ticket).then(() => {
        if (controller.signal.aborted) throw controller.signal.reason
        window.addEventListener('message', receive)
        schedule(ticket)
      }).catch((error: unknown) => {
        window.removeEventListener('pagehide', destroy)
        initializing = undefined
        throw error
      })
      return initializing
    },
    onThemeChange(listener) {
      if (controller.signal.aborted) throw controller.signal.reason
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    async apiFetch<T>(subpath: string, init?: RequestInit): Promise<T> {
      return await authorized(checkedPluginUrl(subpath, base, prefix), init) as T
    },
    async rpc<T>(method: string, params: Record<string, unknown> = {}): Promise<T> {
      if (!isRecord(params) || Array.isArray(params)) throw new TypeError('RPC params must be a JSON object')
      const response = await authorized(new URL(prefix + '_rpc', base), jsonPost({ method, params }))
      if (!isRecord(response) || response.ok !== true || !('result' in response)) {
        throw new PluginApiError(200, 'Invalid plugin RPC response')
      }
      return response.result as T
    },
    async signMedia(request) {
      const response = await authorized(new URL('/api/v1/media/sign', base), jsonPost(request))
      if (!isRecord(response) || typeof response.url !== 'string'
        || !/^\/api\/v1\/media\/stream\/[A-Za-z0-9_.-]+$/.test(response.url)
        || typeof response.expires_at !== 'number' || typeof response.content_type !== 'string'
        || typeof response.size !== 'number') {
        throw new PluginApiError(200, 'Invalid signed media response')
      }
      return {
        url: response.url, fullUrl: new URL(response.url, base).href, expiresAt: response.expires_at,
        contentType: response.content_type, size: response.size,
      }
    },
    getIdentity: () => identity && { ...identity },
    getScopedToken: () => scopedToken,
    destroy,
  }
}

export async function bootstrapChildBridge(options?: PluginUiClientOptions): Promise<PluginUiClient> {
  const client = createPluginUiClient(options)
  await client.init()
  return client
}
