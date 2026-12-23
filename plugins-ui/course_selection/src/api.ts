import {
  PluginApiError,
  createPluginUiClient,
  type PluginUiClient,
  type Theme,
  type ThemeConfig,
} from '@fuckclassroom/plugin-ui-sdk'
import type {
  AutoSelectionEnqueueResponse,
  AutoSelectionListResponse,
  AutoSelectionMutationResponse,
  CatalogQueryParams,
  CatalogQueryResponse,
  Hy2ProxyStatus,
  LogoutResponse,
  SelectionInfoViewResponse,
  SelectionOverviewResponse,
  TaskStartResponse,
  TaskStatusResponse,
} from './types'

export const PLUGIN_ID = 'course_selection'

export interface BridgeConnection {
  client: PluginUiClient | null
  standalone: boolean
  theme: Theme
  reason?: string
}

export function extractErrorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof PluginApiError) {
    if (typeof error.detail === 'string' && error.detail.trim()) return error.detail
    return `请求失败（HTTP ${error.status}）`
  }
  if (error instanceof Error && error.message.trim()) return error.message
  return fallback
}

export async function connectCourseSelectionBridge(
  onThemeChange: (config: ThemeConfig) => void,
): Promise<{ connection: BridgeConnection; dispose: () => void }> {
  const hashParams = new URLSearchParams(window.location.hash.slice(1))
  const hasChildTicket = /^[a-f0-9]{64}$/.test(hashParams.get('child') ?? '')
  const isLoopback = window.location.hostname === '127.0.0.1'

  if (!hasChildTicket || !isLoopback) {
    const initialTheme: Theme = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
    return {
      connection: {
        client: null,
        standalone: true,
        theme: initialTheme,
        reason: '当前处于独立预览模式（未检测到桌面宿主 #child 会话票据），请从 FuckClassroom 桌面端打开以连接本地选课服务。',
      },
      dispose: () => {},
    }
  }

  const client = createPluginUiClient({ pluginId: PLUGIN_ID })
  let unsubscribe = () => {}
  try {
    await client.init()
    unsubscribe = client.onThemeChange(onThemeChange)
    const theme: Theme = client.getIdentity()?.theme ?? 'light'
    return {
      connection: {
        client,
        standalone: false,
        theme,
      },
      dispose: () => {
        unsubscribe()
        client.destroy()
      },
    }
  } catch (error) {
    client.destroy()
    return {
      connection: {
        client: null,
        standalone: true,
        theme: document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light',
        reason: `无法连接到桌面宿主桥接（${extractErrorMessage(error, '桥接初始化失败')}），当前已回退为独立预览模式。`,
      },
      dispose: () => {},
    }
  }
}

function jsonInit(method: string, body?: unknown): RequestInit {
  if (body === undefined) return { method }
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export function fetchOverview(client: PluginUiClient): Promise<SelectionOverviewResponse> {
  return client.apiFetch<SelectionOverviewResponse>('overview')
}

export function startAcademicLogin(
  client: PluginUiClient,
  forceInteractive = true,
): Promise<TaskStartResponse> {
  return client.apiFetch<TaskStartResponse>(
    'auth/login',
    jsonInit('POST', { force_interactive: forceInteractive }),
  )
}

export function verifyAcademicSession(client: PluginUiClient): Promise<TaskStartResponse> {
  return client.apiFetch<TaskStartResponse>('auth/verify', jsonInit('POST'))
}

export function logoutAcademicSession(client: PluginUiClient): Promise<LogoutResponse> {
  return client.apiFetch<LogoutResponse>('auth/logout', jsonInit('POST'))
}

export function checkHy2Proxy(client: PluginUiClient): Promise<Hy2ProxyStatus> {
  return client.apiFetch<Hy2ProxyStatus>('hy2/check', jsonInit('POST'))
}

export function fetchSelectionInfoView(
  client: PluginUiClient,
  viewKey: string,
): Promise<SelectionInfoViewResponse> {
  return client.apiFetch<SelectionInfoViewResponse>(`info/${encodeURIComponent(viewKey)}`)
}

export function refreshSelectionInfo(
  client: PluginUiClient,
  view: string,
  batchKey = '',
): Promise<TaskStartResponse> {
  return client.apiFetch<TaskStartResponse>(
    'info/refresh',
    jsonInit('POST', { view, batch_key: batchKey }),
  )
}

export function fetchSelectionTask(
  client: PluginUiClient,
  taskId: string,
): Promise<TaskStatusResponse> {
  return client.apiFetch<TaskStatusResponse>(`tasks/${encodeURIComponent(taskId)}`)
}

export function queryCatalog(
  client: PluginUiClient,
  params: CatalogQueryParams,
): Promise<CatalogQueryResponse> {
  const qs = new URLSearchParams()
  if (params.q) qs.set('q', params.q)
  if (params.department) qs.set('department', params.department)
  if (params.campus) qs.set('campus', params.campus)
  if (params.weekday) qs.set('weekday', params.weekday)
  if (params.only_available) qs.set('only_available', 'true')
  if (params.sort_by) qs.set('sort_by', params.sort_by)
  if (params.sort_dir) qs.set('sort_dir', params.sort_dir)
  qs.set('page', String(params.page ?? 1))
  qs.set('page_size', String(params.page_size ?? 50))
  return client.apiFetch<CatalogQueryResponse>(`catalog?${qs.toString()}`)
}

export function refreshCatalogSnapshot(
  client: PluginUiClient,
  semesterId = '',
): Promise<TaskStartResponse> {
  return client.apiFetch<TaskStartResponse>(
    'catalog/refresh',
    jsonInit('POST', { semester_id: semesterId }),
  )
}

export function fetchAutoSelectionJobs(
  client: PluginUiClient,
): Promise<AutoSelectionListResponse> {
  return client.apiFetch<AutoSelectionListResponse>('auto-selection')
}

export function enqueueAutoSelection(
  client: PluginUiClient,
  lessonId: number,
  batchKey?: string | null,
): Promise<AutoSelectionEnqueueResponse> {
  const body: { lesson_id: number; batch_key?: string | null } = { lesson_id: lessonId }
  if (batchKey !== undefined) {
    body.batch_key = batchKey
  }
  return client.apiFetch<AutoSelectionEnqueueResponse>('auto-selection', jsonInit('POST', body))
}

export function startAutoSelectionJob(
  client: PluginUiClient,
  jobId: string,
): Promise<AutoSelectionMutationResponse> {
  return client.apiFetch<AutoSelectionMutationResponse>(
    `auto-selection/${encodeURIComponent(jobId)}/start`,
    jsonInit('POST'),
  )
}

export function stopAutoSelectionJob(
  client: PluginUiClient,
  jobId: string,
): Promise<AutoSelectionMutationResponse> {
  return client.apiFetch<AutoSelectionMutationResponse>(
    `auto-selection/${encodeURIComponent(jobId)}/stop`,
    jsonInit('POST'),
  )
}

export function deleteAutoSelectionJob(
  client: PluginUiClient,
  jobId: string,
): Promise<AutoSelectionMutationResponse> {
  return client.apiFetch<AutoSelectionMutationResponse>(
    `auto-selection/${encodeURIComponent(jobId)}`,
    jsonInit('DELETE'),
  )
}
