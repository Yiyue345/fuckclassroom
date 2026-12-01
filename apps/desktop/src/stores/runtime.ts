import { THEME_TOKENS } from '@fuckclassroom/plugin-ui-sdk'
import type { Theme, ThemeConfig } from '@fuckclassroom/plugin-ui-sdk'
import { Channel, invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { errorText, hostRequest } from '../bridge'
import type {
  BootstrapStatus,
  EventEnvelope,
  HealthResponse,
  ManagedDirKind,
  RuntimeInfo,
  SidecarConfig,
  TrayBehavior,
} from '../bridge'

export type Transport = 'Event' | 'Channel' | 'Snapshot'
export type ObservedEvent = { event: EventEnvelope; transports: Transport[] }
export type ToastNotice = { id: number; tone: 'info' | 'success' | 'warning' | 'error'; text: string }

const MAX_EVENTS = 256
const THEME_STORAGE_KEY = 'fc.desktop.theme'

type EventSubscriber = (event: EventEnvelope, transport: Transport) => void

export const useRuntimeStore = defineStore('runtime', () => {
  const bootstrap = shallowRef<BootstrapStatus>({
    phase: 'checking_runtime',
    progress: 8,
    message: '正在初始化桌面宿主…',
    detail: null,
    runtimeMode: 'dev',
    appRoot: '',
    logsDir: '',
    dataDir: '',
    pythonExecutable: null,
    uvPath: null,
    sidecar: null,
    error: null,
  })

  const config = shallowRef<SidecarConfig>()
  const health = shallowRef<HealthResponse>()
  const runtimeInfo = shallowRef<RuntimeInfo>()
  const generation = ref<number>()
  const ready = ref(false)
  const syncing = ref(false)
  const connectionError = ref('')
  const trayBehavior = ref<TrayBehavior>({ minimizeToTrayOnClose: true })
  const theme = ref<Theme>(readInitialTheme())
  const events = shallowRef<ObservedEvent[]>([])
  const counts = ref({ Event: 0, Channel: 0 })
  const toasts = ref<ToastNotice[]>([])
  const overlayDepth = ref(0)

  let unlistenBootstrap: (() => void) | undefined
  let unlistenEvent: (() => void) | undefined
  let started = false
  let connectPromise: Promise<void> | null = null
  let nextToastId = 1
  const subscribers = new Set<EventSubscriber>()

  const isDesktopBackend = computed(() => health.value?.mode === 'desktop')
  const showBootstrapOverlay = computed(() => !ready.value || bootstrap.value.phase !== 'ready')

  function readInitialTheme(): Theme {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY)
      if (saved === 'dark' || saved === 'light') return saved
    } catch {
      // Ignore storage failures in restricted webviews.
    }
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  }

  function applyTheme(next: Theme) {
    theme.value = next
    document.documentElement.dataset.theme = next
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next)
    } catch {
      // Ignore storage failures.
    }
  }

  applyTheme(theme.value)

  function getTheme(): ThemeConfig {
    const styles = getComputedStyle(document.documentElement)
    return {
      theme: theme.value,
      tokens: Object.fromEntries(THEME_TOKENS.map((name) => [name, styles.getPropertyValue(name).trim()])),
    }
  }

  function pushToast(text: string, tone: ToastNotice['tone'] = 'info', durationMs = 3600) {
    const id = nextToastId++
    toasts.value = [...toasts.value.slice(-2), { id, tone, text }]
    window.setTimeout(() => {
      toasts.value = toasts.value.filter((item) => item.id !== id)
    }, durationMs)
  }

  function dismissToast(id: number) {
    toasts.value = toasts.value.filter((item) => item.id !== id)
  }

  async function setOverlayOpen(open: boolean) {
    const next = Math.max(0, overlayDepth.value + (open ? 1 : -1))
    const changedVisibility = (overlayDepth.value === 0) !== (next === 0)
    overlayDepth.value = next
    if (changedVisibility) {
      await invoke('set_plugin_child_webview_visible', { visible: next === 0 }).catch(() => undefined)
    }
  }

  function subscribeEvents(fn: EventSubscriber): () => void {
    subscribers.add(fn)
    return () => subscribers.delete(fn)
  }

  function accept(batch: EventEnvelope[], transport: Transport) {
    const merged = new Map(events.value.map((row) => [row.event.sequence, row]))
    let reloaded = false
    for (const event of batch) {
      if (event.schema_version !== 1 || event.session_id !== config.value?.sessionId) continue
      if (transport !== 'Snapshot') counts.value[transport]++
      const row = merged.get(event.sequence)
      const transports = row?.transports ?? []
      if (!transports.includes(transport)) {
        merged.set(event.sequence, { event, transports: [...transports, transport] })
      }
      if (event.type === 'runtime.reloaded') {
        generation.value = Math.max(generation.value ?? 0, event.runtime_generation)
        reloaded = true
      }
      for (const subscriber of subscribers) {
        try {
          subscriber(event, transport)
        } catch {
          // Never allow one subscriber to break event fan-out.
        }
      }
    }
    events.value = [...merged.values()]
      .sort((a, b) => b.event.sequence - a.event.sequence)
      .slice(0, MAX_EVENTS)
    if (reloaded && ready.value) {
      void refreshRuntimeInfo()
    }
  }

  async function loadSnapshot() {
    accept(await invoke<EventEnvelope[]>('get_event_snapshot'), 'Snapshot')
  }

  async function refreshRuntimeInfo() {
    if (!config.value) return
    try {
      const [nextHealth, nextInfo] = await Promise.all([
        hostRequest<HealthResponse>(config.value, '/api/v1/health'),
        hostRequest<RuntimeInfo>(config.value, '/api/v1/runtime/info').catch(() => undefined),
      ])
      health.value = nextHealth
      generation.value = nextHealth.runtime_generation
      if (nextInfo) runtimeInfo.value = nextInfo
    } catch (error) {
      connectionError.value = errorText(error)
    }
  }

  async function connectToSidecar(sidecar: SidecarConfig) {
    if (connectPromise) return connectPromise
    connectPromise = (async () => {
      syncing.value = true
      connectionError.value = ''
      unlistenEvent?.()
      unlistenEvent = undefined
      try {
        if (config.value?.sessionId !== sidecar.sessionId) {
          events.value = []
          counts.value = { Event: 0, Channel: 0 }
          generation.value = undefined
          runtimeInfo.value = undefined
        }
        config.value = sidecar
        const nextHealth = await hostRequest<HealthResponse>(sidecar, '/api/v1/health')
        if (nextHealth.session_id !== sidecar.sessionId) {
          throw new Error('Sidecar 会话 ID 与启动握手不一致')
        }
        health.value = nextHealth
        generation.value = nextHealth.runtime_generation

        const proof = await invoke<{ ok: boolean; secret: string }>('privileged_host_probe')
        if (!proof.ok || proof.secret !== 'HOST_ONLY_CAPABILITY') {
          throw new Error('主窗口高权限 IPC 探针校验失败')
        }
        Object.defineProperty(window, '__FC_HOST_SECRET__', {
          value: proof.secret,
          configurable: true,
        })

        unlistenEvent = await listen<EventEnvelope>('fc://event', (message) => {
          accept([message.payload], 'Event')
        })
        const onEvent = new Channel<EventEnvelope>((message) => accept([message], 'Channel'))
        await invoke('subscribe_event_channel', { onEvent })
        await loadSnapshot()

        const info = await hostRequest<RuntimeInfo>(sidecar, '/api/v1/runtime/info').catch(() => undefined)
        if (info) runtimeInfo.value = info
        ready.value = true
      } catch (error) {
        ready.value = false
        connectionError.value = errorText(error)
      } finally {
        syncing.value = false
        connectPromise = null
      }
    })()
    return connectPromise
  }

  function applyBootstrapUpdate(status: BootstrapStatus) {
    bootstrap.value = status
    if (status.phase === 'failed') {
      ready.value = false
      connectionError.value = status.error || status.message
      return
    }
    if (status.phase === 'ready' && status.sidecar) {
      if (!ready.value || config.value?.sessionId !== status.sidecar.sessionId) {
        void connectToSidecar(status.sidecar)
      }
    } else {
      ready.value = false
    }
  }

  async function init() {
    if (started) return
    started = true
    try {
      unlistenBootstrap = await listen<BootstrapStatus>('fc://bootstrap', (message) => {
        applyBootstrapUpdate(message.payload)
      })
      const [status, tray] = await Promise.all([
        invoke<BootstrapStatus>('get_bootstrap_status'),
        invoke<TrayBehavior>('get_tray_behavior').catch(() => ({ minimizeToTrayOnClose: true })),
      ])
      trayBehavior.value = tray
      applyBootstrapUpdate(status)
    } catch (error) {
      connectionError.value = errorText(error)
      bootstrap.value = {
        ...bootstrap.value,
        phase: 'failed',
        message: '无法初始化 Tauri 桌面宿主',
        error: connectionError.value,
      }
    }
  }

  function dispose() {
    unlistenBootstrap?.()
    unlistenBootstrap = undefined
    unlistenEvent?.()
    unlistenEvent = undefined
    started = false
    ready.value = false
  }

  async function restartSidecar() {
    ready.value = false
    connectionError.value = ''
    try {
      const next = await invoke<BootstrapStatus>('restart_sidecar')
      applyBootstrapUpdate(next)
      pushToast('正在重启本地 Python 后端…', 'info')
    } catch (error) {
      connectionError.value = errorText(error)
      pushToast(`重启后端失败：${connectionError.value}`, 'error')
    }
  }

  async function reconnect() {
    if (bootstrap.value.phase === 'ready' && bootstrap.value.sidecar) {
      await connectToSidecar(bootstrap.value.sidecar)
      return
    }
    await restartSidecar()
  }

  async function triggerReload() {
    if (!config.value) return
    const result = await hostRequest<{ ok: boolean; runtime_generation: number; reloading: boolean }>(
      config.value,
      '/api/v1/runtime/reload',
      { method: 'POST' },
    )
    pushToast(`已调度插件运行时热重载（当前 Gen ${result.runtime_generation}）`, 'info')
    window.setTimeout(() => void refreshRuntimeInfo(), 450)
    return result
  }

  async function setMinimizeToTray(enabled: boolean) {
    const updated = await invoke<TrayBehavior>('set_tray_behavior', {
      minimizeToTrayOnClose: enabled,
    })
    trayBehavior.value = updated
    pushToast(
      updated.minimizeToTrayOnClose ? '已开启：关闭窗口时隐藏到系统托盘' : '已关闭：关闭窗口时直接退出应用',
      'success',
    )
  }

  async function sendTestNotification() {
    await invoke('send_test_notification', {
      title: 'FuckClassroom 桌面通知',
      body: `本地后端在线（Gen ${generation.value ?? 1}），系统通知与托盘通道正常。`,
    })
    pushToast('已发送原生系统通知', 'success')
  }

  async function openManagedDir(kind: ManagedDirKind) {
    await invoke('open_managed_dir', { kind })
  }

  async function quitApp() {
    await invoke('quit_app')
  }

  function request<T>(path: string, init?: RequestInit): Promise<T> {
    if (!config.value) throw new Error('Sidecar 尚未连接')
    return hostRequest<T>(config.value, path, init)
  }

  return {
    bootstrap,
    config,
    health,
    runtimeInfo,
    generation,
    ready,
    syncing,
    connectionError,
    trayBehavior,
    theme,
    events,
    counts,
    toasts,
    overlayDepth,
    isDesktopBackend,
    showBootstrapOverlay,
    setTheme: applyTheme,
    getTheme,
    pushToast,
    dismissToast,
    setOverlayOpen,
    subscribeEvents,
    loadSnapshot,
    refreshRuntimeInfo,
    init,
    dispose,
    restartSidecar,
    reconnect,
    triggerReload,
    setMinimizeToTray,
    sendTestNotification,
    openManagedDir,
    quitApp,
    request,
  }
})
