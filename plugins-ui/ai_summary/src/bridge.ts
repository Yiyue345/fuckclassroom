import {
  PluginApiError,
  applyThemeConfig,
  createPluginUiClient,
  type PluginUiClient,
  type Theme,
  type ThemeConfig,
} from '@fuckclassroom/plugin-ui-sdk'

export type BridgeMode = 'connecting' | 'connected' | 'standalone' | 'error'

export interface BridgeHandle {
  client: PluginUiClient | null
  mode: BridgeMode
  theme: Theme
  errorMessage: string
  unsubscribeTheme?: () => void
}

const CHILD_TICKET_PATTERN = /^[a-f0-9]{64}$/

export function hasChildBridgeContext(): boolean {
  if (typeof window === 'undefined') return false
  const isLoopback =
    window.location.protocol === 'http:' && window.location.hostname === '127.0.0.1'
  const ticket = new URLSearchParams(window.location.hash.slice(1)).get('child')
  return isLoopback && Boolean(ticket && CHILD_TICKET_PATTERN.test(ticket))
}

let themeTransitionTimer: number | undefined

export function applyThemeSmoothly(theme: Theme, tokens?: Record<string, string>): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.classList.add('theme-transitioning')
  if (tokens) {
    applyThemeConfig({ theme, tokens })
  } else {
    root.dataset.theme = theme
  }
  window.clearTimeout(themeTransitionTimer)
  themeTransitionTimer = window.setTimeout(() => {
    root.classList.remove('theme-transitioning')
  }, 260)
}

export async function connectPluginBridge(
  pluginId: string,
  onTheme: (config: ThemeConfig) => void,
): Promise<BridgeHandle> {
  if (!hasChildBridgeContext()) {
    const prefersDark =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-color-scheme: dark)').matches
    const theme: Theme = prefersDark ? 'dark' : 'light'
    document.documentElement.dataset.theme = theme
    return {
      client: null,
      mode: 'standalone',
      theme,
      errorMessage: '',
    }
  }

  try {
    const client = createPluginUiClient({ pluginId })
    const unsubscribeTheme = client.onThemeChange((config) => {
      applyThemeSmoothly(config.theme, config.tokens)
      onTheme(config)
    })
    await client.init()
    const identity = client.getIdentity()
    const theme: Theme = identity?.theme ?? 'light'
    return {
      client,
      mode: 'connected',
      theme,
      errorMessage: '',
      unsubscribeTheme,
    }
  } catch (error) {
    return {
      client: null,
      mode: 'error',
      theme: 'light',
      errorMessage: extractErrorMessage(error, '无法初始化桌面宿主桥接'),
    }
  }
}

export function isNotFoundError(error: unknown): boolean {
  return error instanceof PluginApiError && error.status === 404
}

export function extractErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof PluginApiError) {
    if (typeof error.detail === 'string' && error.detail.trim()) {
      return error.detail.trim()
    }
    if (
      error.detail &&
      typeof error.detail === 'object' &&
      'message' in error.detail &&
      typeof (error.detail as { message: unknown }).message === 'string'
    ) {
      return (error.detail as { message: string }).message
    }
    return `请求失败（HTTP ${error.status}）`
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim()
  }
  return fallback
}
