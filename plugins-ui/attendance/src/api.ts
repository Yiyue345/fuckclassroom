import {
  PluginApiError,
  createPluginUiClient,
  type PluginUiClient,
  type Theme,
  type ThemeConfig,
} from '@fuckclassroom/plugin-ui-sdk'
import type {
  AttendanceStatusResponse,
  KetangpaiSessionMutationResponse,
  QrScanResponse,
  QrScannerStatus,
  SmsSendResponse,
  SmsStartResponse,
} from './types'

export const PLUGIN_ID = 'attendance'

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

export async function connectAttendanceBridge(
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
        reason: '当前处于独立预览模式（未检测到桌面宿主 #child 会话票据），界面仅作展示，需从 FuckClassroom 桌面端打开以连接本地服务。',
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

export function fetchAttendanceStatus(client: PluginUiClient): Promise<AttendanceStatusResponse> {
  return client.apiFetch<AttendanceStatusResponse>('status')
}

export function fetchQrStatus(client: PluginUiClient): Promise<QrScannerStatus> {
  return client.apiFetch<QrScannerStatus>('qr/status')
}

export function loginKetangpaiPassword(
  client: PluginUiClient,
  account: string,
  password: string,
): Promise<KetangpaiSessionMutationResponse> {
  return client.apiFetch<KetangpaiSessionMutationResponse>(
    'ketangpai/login',
    jsonInit('POST', { account, password }),
  )
}

export function verifyKetangpaiSession(
  client: PluginUiClient,
): Promise<KetangpaiSessionMutationResponse> {
  return client.apiFetch<KetangpaiSessionMutationResponse>('ketangpai/verify', jsonInit('POST'))
}

export function logoutKetangpaiSession(
  client: PluginUiClient,
): Promise<KetangpaiSessionMutationResponse> {
  return client.apiFetch<KetangpaiSessionMutationResponse>('ketangpai/logout', jsonInit('POST'))
}

export function startKetangpaiSms(
  client: PluginUiClient,
  mobile: string,
): Promise<SmsStartResponse> {
  return client.apiFetch<SmsStartResponse>('ketangpai/sms/start', jsonInit('POST', { mobile }))
}

/**
 * Fetch the SMS graphic captcha strictly with an Authorization Bearer header
 * and convert it into a local Blob URL — never put scoped tokens in URL queries.
 */
export async function fetchSmsCaptchaBlobUrl(
  client: PluginUiClient,
  sessionId: string,
): Promise<string> {
  const token = client.getScopedToken()
  if (!token) {
    throw new Error('插件桥接尚未就绪，无法拉取图形验证码')
  }
  const url = new URL(
    `/api/v1/plugins/${PLUGIN_ID}/ketangpai/sms/captcha?session_id=${encodeURIComponent(sessionId)}`,
    window.location.origin,
  )
  const response = await fetch(url, {
    method: 'GET',
    headers: { Authorization: `Bearer ${token}` },
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    mode: 'cors',
  })
  if (!response.ok) {
    let detail = `无法加载图形验证码（HTTP ${response.status}）`
    try {
      const payload = (await response.json()) as { detail?: unknown }
      if (typeof payload.detail === 'string' && payload.detail.trim()) {
        detail = payload.detail
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new PluginApiError(response.status, detail)
  }
  const blob = await response.blob()
  return URL.createObjectURL(blob)
}

export function sendKetangpaiSms(
  client: PluginUiClient,
  sessionId: string,
  captcha: string,
): Promise<SmsSendResponse> {
  return client.apiFetch<SmsSendResponse>(
    'ketangpai/sms/send',
    jsonInit('POST', { session_id: sessionId, captcha }),
  )
}

export function verifyKetangpaiSms(
  client: PluginUiClient,
  sessionId: string,
  code: string,
): Promise<KetangpaiSessionMutationResponse> {
  return client.apiFetch<KetangpaiSessionMutationResponse>(
    'ketangpai/sms/verify',
    jsonInit('POST', { session_id: sessionId, code }),
  )
}

export function triggerSlideQrScan(
  client: PluginUiClient,
  courseId: string,
  lessonId: string,
  slideId: number,
): Promise<QrScanResponse> {
  const path = `live/${encodeURIComponent(courseId)}/${encodeURIComponent(lessonId)}/ppt/${encodeURIComponent(String(slideId))}/qr`
  return client.apiFetch<QrScanResponse>(path, jsonInit('POST'))
}
