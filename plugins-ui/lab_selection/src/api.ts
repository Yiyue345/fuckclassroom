import {
  PluginApiError,
  createPluginUiClient,
  type PluginUiClient,
  type Theme,
  type ThemeConfig,
} from '@fuckclassroom/plugin-ui-sdk'
import type {
  LabActionResult,
  LabCoursesResponse,
  LabSlotItem,
  LabStatusResponse,
  LabSubjectGroup,
  LabWaitlistAddResponse,
  LabWaitlistDeleteResponse,
  LabWaitlistJob,
  TaskStartResponse,
} from './types'

export const PLUGIN_ID = 'lab_selection'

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

export async function connectLabSelectionBridge(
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
        reason: '当前处于独立预览模式（未检测到桌面宿主 #child 会话票据），请从 FuckClassroom 桌面端打开以连接本地实验选课服务。',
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

export function fetchLabStatus(client: PluginUiClient): Promise<LabStatusResponse> {
  return client.apiFetch<LabStatusResponse>('status')
}

export function startLabLogin(client: PluginUiClient): Promise<TaskStartResponse> {
  return client.apiFetch<TaskStartResponse>('auth/login', jsonInit('POST'))
}

export function fetchLabCourses(
  client: PluginUiClient,
  semester = '',
  page = 1,
): Promise<LabCoursesResponse> {
  const qs = new URLSearchParams()
  if (semester) qs.set('semester', semester)
  qs.set('page', String(page))
  return client.apiFetch<LabCoursesResponse>(`courses?${qs.toString()}`)
}

export function fetchLabSubjects(
  client: PluginUiClient,
  taskId: string,
): Promise<LabSubjectGroup[]> {
  const qs = new URLSearchParams({ task_id: taskId })
  return client.apiFetch<LabSubjectGroup[]>(`subjects?${qs.toString()}`)
}

export function fetchLabSlots(
  client: PluginUiClient,
  taskId: string,
  subjectId: string,
): Promise<LabSlotItem[]> {
  const qs = new URLSearchParams({ task_id: taskId, subject_id: subjectId })
  return client.apiFetch<LabSlotItem[]>(`slots?${qs.toString()}`)
}

export function submitLabSelect(
  client: PluginUiClient,
  payload: { task_id: string; group_id?: string; subject_id?: string; item_ids?: string },
): Promise<LabActionResult> {
  return client.apiFetch<LabActionResult>('select', jsonInit('POST', payload))
}

export function submitLabDrop(
  client: PluginUiClient,
  payload: { task_id: string; group_id?: string; subject_id?: string },
): Promise<LabActionResult> {
  return client.apiFetch<LabActionResult>('drop', jsonInit('POST', payload))
}

export function fetchLabWaitlist(client: PluginUiClient): Promise<LabWaitlistJob[]> {
  return client.apiFetch<LabWaitlistJob[]>('waitlist')
}

export function addLabWaitlist(
  client: PluginUiClient,
  payload: {
    task_id: string
    group_id?: string
    subject_id?: string
    item_ids?: string
    label: string
    interval: number
  },
): Promise<LabWaitlistAddResponse> {
  return client.apiFetch<LabWaitlistAddResponse>('waitlist', jsonInit('POST', payload))
}

export function deleteLabWaitlist(
  client: PluginUiClient,
  entryId: string,
): Promise<LabWaitlistDeleteResponse> {
  return client.apiFetch<LabWaitlistDeleteResponse>(
    `waitlist/${encodeURIComponent(entryId)}`,
    jsonInit('DELETE'),
  )
}
