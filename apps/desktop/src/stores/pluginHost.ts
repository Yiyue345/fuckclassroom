import { invoke } from '@tauri-apps/api/core'
import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch } from 'vue'
import { errorText, HttpError } from '../bridge'
import type {
  EventEnvelope,
  MicroSlotInvokeResponse,
  PluginMicroSlot,
  PluginNavItem,
  PluginPageInfo,
  PluginSettingsSection,
  PluginViewBounds,
  PluginViewPoolSnapshot,
  PluginViewSessionResponse,
  PluginViewSnapshot,
  UiExtensionsResponse,
} from '../bridge'
import { useRuntimeStore } from './runtime'

export type PluginHostSession = {
  viewId: string
  pluginUiUrl: string
  runtimeGeneration: number
  keepAlive: boolean
  lastSearch: string
}

const DEFAULT_CACHE_LIMIT = 8

const EMPTY_EXTENSIONS: UiExtensionsResponse = {
  nav_items: [],
  micro_slots: {},
  pages: [],
  settings_sections: [],
}

const EMPTY_POOL: PluginViewPoolSnapshot = {
  maxCached: 2,
  activePluginId: null,
  globalOverlayHidden: false,
  views: [],
}

export const usePluginHostStore = defineStore('pluginHost', () => {
  const runtime = useRuntimeStore()

  const extensions = shallowRef<UiExtensionsResponse>(EMPTY_EXTENSIONS)
  const loaded = ref(false)
  const loadingExtensions = ref(false)
  const extensionsError = ref('')

  const sessionsByPlugin = ref<Record<string, PluginHostSession>>({})
  const poolSnapshot = shallowRef<PluginViewPoolSnapshot>(EMPTY_POOL)
  const mountingPluginId = ref<string | null>(null)
  const mountError = ref('')
  const invokingSlots = ref<Record<string, boolean>>({})

  let unsubscribeEvents: (() => void) | undefined
  let unsubscribeTheme: (() => void) | undefined
  let refreshTimer: number | undefined
  let mountSeq = 0

  const navItems = computed<PluginNavItem[]>(() => extensions.value.nav_items ?? [])
  const microSlots = computed<Record<string, PluginMicroSlot[]>>(() => extensions.value.micro_slots ?? {})
  const pages = computed<PluginPageInfo[]>(() => extensions.value.pages ?? [])
  const settingsSections = computed<PluginSettingsSection[]>(() => extensions.value.settings_sections ?? [])

  const pagesByPluginId = computed<Record<string, PluginPageInfo>>(() => {
    const map: Record<string, PluginPageInfo> = {}
    for (const page of pages.value) {
      map[page.plugin_id] = page
    }
    return map
  })

  const cachedCount = computed(() => poolSnapshot.value.views.length)

  function hasPage(pluginId: string): boolean {
    return Boolean(pagesByPluginId.value[pluginId])
  }

  function getPage(pluginId: string): PluginPageInfo | undefined {
    return pagesByPluginId.value[pluginId]
  }

  function getMicroSlots(slotName: string): PluginMicroSlot[] {
    return microSlots.value[slotName] ?? []
  }

  function getViewSnapshot(pluginId: string): PluginViewSnapshot | undefined {
    return poolSnapshot.value.views.find((view) => view.pluginId === pluginId)
  }

  function isSlotInvoking(pluginId: string, slotId: string): boolean {
    return Boolean(invokingSlots.value[`${pluginId}:${slotId}`])
  }

  async function revokeBackendSession(pluginId: string, viewId: string) {
    if (!runtime.ready || !runtime.config) return
    try {
      await runtime.request<void>(
        `/api/v1/host/plugins/${encodeURIComponent(pluginId)}/views/${encodeURIComponent(viewId)}`,
        { method: 'DELETE' },
      )
    } catch {
      // Best-effort cleanup; ignore 404/403 when already invalidated.
    }
  }

  function reconcileSessionsWithPool(snapshot: PluginViewPoolSnapshot) {
    const liveIds = new Set(snapshot.views.map((view) => view.pluginId))
    const current = sessionsByPlugin.value
    let changed = false
    const next: Record<string, PluginHostSession> = {}
    for (const [pluginId, session] of Object.entries(current)) {
      const viewMeta = snapshot.views.find((item) => item.pluginId === pluginId)
      if (!liveIds.has(pluginId)) {
        changed = true
        void revokeBackendSession(pluginId, session.viewId)
      } else {
        const keepAlive = viewMeta ? viewMeta.keepAlive : session.keepAlive
        if (keepAlive !== session.keepAlive) changed = true
        next[pluginId] = { ...session, keepAlive }
      }
    }
    if (changed) {
      sessionsByPlugin.value = next
    }
  }

  async function ensurePoolCacheLimit(): Promise<void> {
    try {
      const snapshot = await invoke<PluginViewPoolSnapshot>('set_plugin_view_cache_limit', {
        maxCached: DEFAULT_CACHE_LIMIT,
      })
      poolSnapshot.value = snapshot
      reconcileSessionsWithPool(snapshot)
    } catch {
      // Ignore outside Tauri or if pool limit cannot be adjusted.
    }
  }

  async function refreshPoolSnapshot(): Promise<PluginViewPoolSnapshot> {
    try {
      const snapshot = await invoke<PluginViewPoolSnapshot>('list_plugin_webviews')
      poolSnapshot.value = snapshot
      reconcileSessionsWithPool(snapshot)
      return snapshot
    } catch {
      return poolSnapshot.value
    }
  }

  async function fetchExtensions() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loadingExtensions.value = true
    extensionsError.value = ''
    try {
      const data = await runtime.request<UiExtensionsResponse>('/api/v1/host/ui-extensions')
      extensions.value = {
        nav_items: data.nav_items ?? [],
        micro_slots: data.micro_slots ?? {},
        pages: data.pages ?? [],
        settings_sections: data.settings_sections ?? [],
      }
      loaded.value = true
    } catch (error) {
      extensionsError.value = errorText(error)
    } finally {
      loadingExtensions.value = false
    }
  }

  async function pushViewTheme(pluginId: string, viewId: string) {
    await runtime.request<void>(
      `/api/v1/host/plugins/${encodeURIComponent(pluginId)}/views/${encodeURIComponent(viewId)}`,
      {
        method: 'PUT',
        body: JSON.stringify(runtime.getTheme()),
      },
    )
  }

  async function openPluginPage(
    pluginId: string,
    bounds: PluginViewBounds,
    options?: { forceReload?: boolean; keepAlive?: boolean; search?: string },
  ): Promise<PluginViewPoolSnapshot | null> {
    if (!runtime.ready || !runtime.isDesktopBackend) return null
    const seq = ++mountSeq
    mountingPluginId.value = pluginId
    mountError.value = ''

    try {
      const currentPool = await refreshPoolSnapshot()
      if (seq !== mountSeq) return null

      const existing = sessionsByPlugin.value[pluginId]
      const inPool = currentPool.views.some((view) => view.pluginId === pluginId)
      const generationMatches =
        existing !== undefined &&
        (runtime.generation === undefined || existing.runtimeGeneration === runtime.generation)

      const requestedSearch = options?.search ?? ''
      let resolvedSearch = requestedSearch
      let activeSession: PluginHostSession | null = null

      // An active child can change lessons internally without changing its launch URL.
      // Rotate the view ticket on repeated explicit destinations, not sidebar restores.
      const params = new URLSearchParams(requestedSearch)
      const repeatDestination = existing?.lastSearch === requestedSearch &&
        (params.has('lesson_id') || params.has('tab'))
      if (!options?.forceReload && !repeatDestination && existing && inPool && generationMatches) {
        try {
          await pushViewTheme(pluginId, existing.viewId)
          activeSession = existing
          if (!requestedSearch && existing.lastSearch) {
            const lastParams = new URLSearchParams(existing.lastSearch)
            // Keep existing deep-link state when returning via the sidebar unless switching away from a dedicated tab.
            if (!lastParams.has('tab') && !lastParams.has('diagnostics')) {
              resolvedSearch = existing.lastSearch
            }
          }
        } catch (error) {
          if (!(error instanceof HttpError && (error.status === 404 || error.status === 403))) {
            throw error
          }
        }
      }

      if (seq !== mountSeq) return null

      let createdNewSession = false
      if (!activeSession) {
        const created = await runtime.request<PluginViewSessionResponse>(
          `/api/v1/host/plugins/${encodeURIComponent(pluginId)}/view`,
          { method: 'POST' },
        )
        if (seq !== mountSeq) {
          void revokeBackendSession(pluginId, created.view_id)
          return null
        }
        await pushViewTheme(pluginId, created.view_id)
        if (seq !== mountSeq) {
          void revokeBackendSession(pluginId, created.view_id)
          return null
        }
        createdNewSession = true
        activeSession = {
          viewId: created.view_id,
          pluginUiUrl: created.plugin_ui_url,
          runtimeGeneration: created.runtime_generation,
          keepAlive: options?.keepAlive ?? created.keep_alive,
          lastSearch: resolvedSearch,
        }
      }

      const targetUrl = new URL(activeSession.pluginUiUrl)
      targetUrl.search = resolvedSearch
      const desiredKeepAlive = options?.keepAlive ?? activeSession.keepAlive
      const snapshot = await invoke<PluginViewPoolSnapshot>('mount_or_activate_plugin_webview', {
        pluginId,
        url: targetUrl.href,
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
        keepAlive: desiredKeepAlive,
      })

      if (seq !== mountSeq) {
        if (createdNewSession) {
          void invoke('close_plugin_webview', { pluginId }).catch(() => {})
          void revokeBackendSession(pluginId, activeSession.viewId)
        }
        await refreshPoolSnapshot()
        return null
      }

      sessionsByPlugin.value = {
        ...sessionsByPlugin.value,
        [pluginId]: { ...activeSession, keepAlive: desiredKeepAlive, lastSearch: resolvedSearch },
      }
      poolSnapshot.value = snapshot
      reconcileSessionsWithPool(snapshot)
      return snapshot
    } catch (error) {
      if (seq === mountSeq) {
        mountError.value = errorText(error)
      }
      return null
    } finally {
      if (seq === mountSeq) {
        mountingPluginId.value = null
      }
    }
  }

  async function resizeActive(bounds: PluginViewBounds) {
    try {
      await invoke('resize_active_plugin_webview', {
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
      })
    } catch {
      // Ignore transient resize errors when no view is active.
    }
  }

  async function toggleKeepAlive(pluginId: string, keepAlive: boolean) {
    try {
      await invoke('set_plugin_webview_keep_alive', { pluginId, keepAlive })
      const current = sessionsByPlugin.value[pluginId]
      if (current) {
        sessionsByPlugin.value = {
          ...sessionsByPlugin.value,
          [pluginId]: { ...current, keepAlive },
        }
      }
      await refreshPoolSnapshot()
      runtime.pushToast(
        keepAlive ? '已开启插件视图后台保活' : '已关闭插件视图后台保活',
        'info',
      )
    } catch (error) {
      runtime.pushToast(`更新保活状态失败：${errorText(error)}`, 'error')
    }
  }

  async function closePluginView(pluginId: string) {
    if (mountingPluginId.value === pluginId) {
      mountSeq += 1
      mountingPluginId.value = null
    }
    const existing = sessionsByPlugin.value[pluginId]
    try {
      await invoke('close_plugin_webview', { pluginId })
    } catch (error) {
      runtime.pushToast(`关闭插件视图失败：${errorText(error)}`, 'error')
    }
    if (existing) {
      const next = { ...sessionsByPlugin.value }
      delete next[pluginId]
      sessionsByPlugin.value = next
      await revokeBackendSession(pluginId, existing.viewId)
    }
    await refreshPoolSnapshot()
  }

  async function closeAllViews() {
    mountSeq += 1
    mountingPluginId.value = null
    const previous = { ...sessionsByPlugin.value }
    try {
      const snapshot = await invoke<PluginViewPoolSnapshot>('close_all_plugin_webviews')
      poolSnapshot.value = snapshot
    } catch (error) {
      runtime.pushToast(`关闭全部插件视图失败：${errorText(error)}`, 'error')
    }
    sessionsByPlugin.value = {}
    await Promise.allSettled(
      Object.entries(previous).map(([pluginId, session]) =>
        revokeBackendSession(pluginId, session.viewId),
      ),
    )
  }

  async function syncThemeToAllViews() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    const entries = Object.entries(sessionsByPlugin.value)
    if (!entries.length) return
    await Promise.allSettled(
      entries.map(([pluginId, session]) => pushViewTheme(pluginId, session.viewId)),
    )
  }

  async function invokeMicroSlot(
    pluginId: string,
    slotId: string,
    params?: Record<string, unknown>,
  ): Promise<MicroSlotInvokeResponse | null> {
    if (!runtime.ready || !runtime.isDesktopBackend) return null
    const key = `${pluginId}:${slotId}`
    invokingSlots.value = { ...invokingSlots.value, [key]: true }
    try {
      const response = await runtime.request<MicroSlotInvokeResponse>(
        `/api/v1/host/plugins/${encodeURIComponent(pluginId)}/micro-slots/${encodeURIComponent(slotId)}/invoke`,
        {
          method: 'POST',
          body: JSON.stringify({ params: params ?? {} }),
          signal: AbortSignal.timeout(20000),
        },
      )
      const allSlots = Object.values(microSlots.value).flat()
      const matched = allSlots.find((item) => item.plugin_id === pluginId && item.id === slotId)
      const resultObj =
        response.result && typeof response.result === 'object'
          ? (response.result as Record<string, unknown>)
          : null
      const resultMessage =
        typeof resultObj?.message === 'string' && resultObj.message.trim()
          ? resultObj.message.trim()
          : ''
      const label = matched?.label || slotId
      runtime.pushToast(resultMessage || `已执行「${label}」`, 'success')
      return response
    } catch (error) {
      runtime.pushToast(`微插槽执行失败：${errorText(error)}`, 'error', 4800)
      return null
    } finally {
      const next = { ...invokingSlots.value }
      delete next[key]
      invokingSlots.value = next
    }
  }

  function handleEnvelope(envelope: EventEnvelope, transport: string) {
    if (transport === 'Snapshot') return
    if (envelope.type === 'runtime.reloaded') {
      const nextGen = envelope.runtime_generation
      const pruned: Record<string, PluginHostSession> = {}
      for (const [pluginId, session] of Object.entries(sessionsByPlugin.value)) {
        if (session.runtimeGeneration >= nextGen) {
          pruned[pluginId] = session
        }
      }
      sessionsByPlugin.value = pruned
      window.clearTimeout(refreshTimer)
      refreshTimer = window.setTimeout(() => {
        void fetchExtensions()
        void refreshPoolSnapshot()
      }, 280)
    }
  }

  function bind() {
    if (!unsubscribeEvents) {
      unsubscribeEvents = runtime.subscribeEvents((event, transport) =>
        handleEnvelope(event, transport),
      )
    }
    if (!unsubscribeTheme) {
      unsubscribeTheme = runtime.subscribeTheme(() => {
        void syncThemeToAllViews()
      })
    }
    watch(
      () => [runtime.ready, runtime.isDesktopBackend] as const,
      ([isReady, isDesktop]) => {
        if (isReady && isDesktop) {
          void fetchExtensions()
          void ensurePoolCacheLimit()
        } else if (!isReady) {
          extensions.value = EMPTY_EXTENSIONS
          loaded.value = false
          sessionsByPlugin.value = {}
          poolSnapshot.value = EMPTY_POOL
          mountError.value = ''
        }
      },
      { immediate: true },
    )
  }

  bind()

  return {
    extensions,
    loaded,
    loadingExtensions,
    extensionsError,
    navItems,
    microSlots,
    pages,
    settingsSections,
    pagesByPluginId,
    sessionsByPlugin,
    poolSnapshot,
    cachedCount,
    mountingPluginId,
    mountError,
    invokingSlots,
    hasPage,
    getPage,
    getMicroSlots,
    getViewSnapshot,
    isSlotInvoking,
    fetchExtensions,
    refreshPoolSnapshot,
    openPluginPage,
    resizeActive,
    toggleKeepAlive,
    closePluginView,
    closeAllViews,
    syncThemeToAllViews,
    invokeMicroSlot,
  }
})
