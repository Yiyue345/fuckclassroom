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
