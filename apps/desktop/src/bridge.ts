import type { PluginConfig, ThemeConfig } from '@fuckclassroom/plugin-ui-sdk'

export type SidecarConfig = { baseUrl: string; sessionToken: string; sessionId: string }
export type MicroSlot = { id: string; slot: string; label: string; rpc_method: 'tasks.demo' }
export type Bootstrap = {
  manifest: {
    id: string
    name: string
    version: string
    ui: { api_version: 1; micro_slots: MicroSlot[]; page: { entry: string } }
  }
  runtime_generation: number
  plugin_ui_url: string
  scoped_plugin_token: string
  view_id: string
}
export type MediaAsset = {
  url: string
  asset_id: 'demo-wav' | 'demo-hls'
  content_type: string
  expires_at: number
  duration: number
  size?: number
}
export type EventEnvelope = {
  schema_version: 1
  session_id: string
  sequence: number
  source: 'task_manager' | 'plugin_runtime'
  runtime_generation: number
  type: string
  task_id: string | null
  timestamp: string
  payload: Record<string, unknown>
}

export const HELLO_PLUGIN = 'hello-desktop'
export const HELLO_API = `/api/v1/plugins/${HELLO_PLUGIN}`
export const HELLO_HOST_API = `/api/v1/host/plugins/${HELLO_PLUGIN}`

export class HttpError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message)
  }
}

export async function hostRequest<T>(config: SidecarConfig, path: string, init?: RequestInit): Promise<T> {
  const url = new URL(path, config.baseUrl)
  if (url.origin !== config.baseUrl) throw new Error('URL is outside the desktop Sidecar')
  const headers = new Headers(init?.headers)
  headers.set('Authorization', `Bearer ${config.sessionToken}`)
  if (init?.body) headers.set('Content-Type', 'application/json')
  const response = await fetch(url, {
    ...init, headers, cache: 'no-store', credentials: 'omit', redirect: 'error',
    signal: init?.signal ?? AbortSignal.timeout(4000),
  })
  if (!response.ok) {
    const data: { detail?: unknown } = await response.json().catch(() => ({}))
    const detail = typeof data.detail === 'string' ? data.detail : response.statusText
    throw new HttpError(response.status, `HTTP ${response.status} ${detail}`)
  }
  if (response.status === 204) return undefined as T
  return await response.json() as T
}

export function themeMessage(view: Bootstrap, theme: ThemeConfig): PluginConfig {
  return { ...theme, scopedToken: view.scoped_plugin_token }
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
