import {
  createPluginUiClient,
  type PluginUiClient,
  type PluginUiIdentity,
  type Theme,
} from '@fuckclassroom/plugin-ui-sdk'
import { onBeforeUnmount, ref, shallowRef } from 'vue'

export type ConnectionMode = 'connecting' | 'connected' | 'standalone' | 'error'

function applySmoothTheme(nextTheme: Theme): void {
  const root = document.documentElement
  root.classList.add('theme-transitioning')
  root.dataset.theme = nextTheme
  window.setTimeout(() => {
    root.classList.remove('theme-transitioning')
  }, 240)
}

export function usePluginClient() {
  const client = shallowRef<PluginUiClient | null>(null)
  const mode = ref<ConnectionMode>('connecting')
  const theme = ref<Theme>(
    document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light',
  )
  const identity = ref<PluginUiIdentity | undefined>(undefined)
  const statusDetail = ref<string>('')

  let unsubscribeTheme: (() => void) | undefined

  async function connect(): Promise<void> {
    mode.value = 'connecting'
    statusDetail.value = ''

    try {
      const instance = createPluginUiClient({ pluginId: 'classroom' })
      await instance.init()

      const currentIdentity = instance.getIdentity()
      identity.value = currentIdentity
      if (currentIdentity?.theme) {
        theme.value = currentIdentity.theme
        document.documentElement.dataset.theme = currentIdentity.theme
      }

      unsubscribeTheme = instance.onThemeChange((config) => {
        theme.value = config.theme
        applySmoothTheme(config.theme)
      })

      client.value = instance
      mode.value = 'connected'
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      const isOutsideHost =
        /child view ID|loopback origin|Invalid plugin ID/i.test(message)
      if (isOutsideHost) {
        mode.value = 'standalone'
        statusDetail.value =
          '当前页面在桌面宿主（Tauri 子 WebView）之外直接打开，未检测到有效的 #child= 凭证。界面已进入独立预览模式；请在 FuckClassroom 桌面端内打开「课程录播」以连接实时会话、直播流与本地文件库。'
      } else {
        mode.value = 'error'
        statusDetail.value = message || '无法连接到 FuckClassroom 桌面桥接服务'
      }
    }
  }

  function toggleStandaloneTheme(): void {
    const next: Theme = theme.value === 'dark' ? 'light' : 'dark'
    theme.value = next
    applySmoothTheme(next)
  }

  onBeforeUnmount(() => {
    unsubscribeTheme?.()
    client.value?.destroy()
  })

  return {
    client,
    mode,
    theme,
    identity,
    statusDetail,
    connect,
    toggleStandaloneTheme,
  }
}
