import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch } from 'vue'
import { errorText, isTimeoutError } from '../bridge'
import type {
  EventEnvelope,
  PluginDeleteResponse,
  PluginEnabledResponse,
  PluginsOverview,
  PluginStatusRow,
  PluginTaskStartResponse,
  RegistryCatalogResponse,
  RegistryPluginRow,
  RegistryPreferencesResponse,
  TaskRecord,
} from '../bridge'
import { useRuntimeStore } from './runtime'
import { useTasksStore } from './tasks'

const REGISTRY_TIMEOUT_MS = 45000
const MUTATION_TIMEOUT_MS = 20000

export const usePluginsStore = defineStore('plugins', () => {
  const runtime = useRuntimeStore()
  const tasksStore = useTasksStore()

  const overview = shallowRef<PluginsOverview | null>(null)
  const loadingInstalled = ref(false)
  const installedError = ref('')
  const togglingIds = ref<Record<string, boolean>>({})
  const removingIds = ref<Record<string, boolean>>({})
  const startingDepIds = ref<Record<string, boolean>>({})
  const startingInstallIds = ref<Record<string, boolean>>({})

  const registry = shallowRef<RegistryCatalogResponse | null>(null)
  const registryLoaded = ref(false)
  const loadingRegistry = ref(false)
  const registryError = ref('')
  const includeBeta = ref(false)
  const savingBeta = ref(false)

  const dependencyTaskIds = ref<Record<string, string>>({})
  const registryTaskIds = ref<Record<string, string>>({})

  let unsubscribe: (() => void) | undefined
  let refreshTimer: number | undefined

  const plugins = computed<PluginStatusRow[]>(() => overview.value?.status_rows ?? [])
  const registryPlugins = computed<RegistryPluginRow[]>(() => registry.value?.plugins ?? [])
  const mutable = computed(() => overview.value?.mutable ?? true)
  const restartRequired = computed(() => overview.value?.restart_required ?? false)
  const sidecarRestartRequired = computed(() =>
    Boolean(
      overview.value?.sidecar_restart_required ||
      plugins.value.some((item) => item.sidecar_restart_required),
    ),
  )
  const reloading = computed(() =>
    Boolean(overview.value?.reload_status?.reloading || runtime.runtimeInfo?.reloading),
  )

  const enabledCount = computed(() => plugins.value.filter((item) => item.current_enabled).length)
  const issueCount = computed(
    () => plugins.value.filter((item) => item.dependency_issue || !item.compatible).length,
  )
  const updatableCount = computed(
    () => registryPlugins.value.filter((item) => item.action === 'update').length,
  )

  function findTaskById(taskId: string | undefined): TaskRecord | undefined {
    if (!taskId) return undefined
    return tasksStore.tasks.find((item) => item.id === taskId)
  }

  function getDependencyTask(plugin: PluginStatusRow): TaskRecord | undefined {
    const tracked = findTaskById(dependencyTaskIds.value[plugin.id])
    if (tracked) return tracked
    const expectedTitle = `安装插件依赖 · ${plugin.name}`
    return tasksStore.tasks.find((item) => item.status === 'running' && item.title === expectedTitle)
  }

  function getRegistryTask(pluginId: string): TaskRecord | undefined {
    const tracked = findTaskById(registryTaskIds.value[pluginId])
    if (tracked) return tracked
    const expectedTitle = `下载或更新插件 · ${pluginId}`
    const fromStore = tasksStore.tasks.find(
      (item) => item.status === 'running' && item.title === expectedTitle,
    )
    if (fromStore) return fromStore
    const snapshotTask = registry.value?.install_tasks?.[pluginId]
    if (snapshotTask && snapshotTask.status === 'running') {
      return findTaskById(snapshotTask.id) ?? snapshotTask
    }
    return undefined
  }

  async function fetchInstalled() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loadingInstalled.value = true
    installedError.value = ''
    try {
      const data = await runtime.request<PluginsOverview>('/api/v1/plugins')
      overview.value = data
    } catch (error) {
      installedError.value = errorText(error)
    } finally {
      loadingInstalled.value = false
    }
  }

  async function fetchRegistry(options?: { refresh?: boolean; includeBeta?: boolean }) {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loadingRegistry.value = true
    registryError.value = ''
    try {
      const params = new URLSearchParams()
      const betaParam = options?.includeBeta ?? (registryLoaded.value ? includeBeta.value : undefined)
      if (typeof betaParam === 'boolean') {
        params.set('include_beta', String(betaParam))
      }
      if (options?.refresh) {
        params.set('refresh', 'true')
      }
      const query = params.toString()
      const path = query ? `/api/v1/plugins/registry?${query}` : '/api/v1/plugins/registry'
      const data = await runtime.request<RegistryCatalogResponse>(path, {
        signal: AbortSignal.timeout(REGISTRY_TIMEOUT_MS),
      })
      registry.value = data
      registryLoaded.value = true
      includeBeta.value = Boolean(data.include_beta)
      if (data.install_tasks) {
        const nextMap = { ...registryTaskIds.value }
        for (const [pluginId, task] of Object.entries(data.install_tasks)) {
          if (task?.id) nextMap[pluginId] = task.id
        }
        registryTaskIds.value = nextMap
      }
    } catch (error) {
      registryError.value = isTimeoutError(error)
        ? '连接插件市场超时，请稍后重试'
        : errorText(error)
    } finally {
      loadingRegistry.value = false
    }
  }

  async function setIncludeBeta(enabled: boolean) {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    savingBeta.value = true
    try {
      const res = await runtime.request<RegistryPreferencesResponse>('/api/v1/plugins/registry/preferences', {
        method: 'POST',
        body: JSON.stringify({ include_beta: enabled }),
      })
      includeBeta.value = Boolean(res.include_beta)
      runtime.pushToast(
        includeBeta.value ? '已开启 Beta 预览通道，正在刷新市场目录' : '已切换回稳定版通道，正在刷新市场目录',
        'info',
      )
      await fetchRegistry({ includeBeta: includeBeta.value, refresh: true })
    } catch (error) {
      runtime.pushToast(`保存通道偏好失败：${errorText(error)}`, 'error')
    } finally {
      savingBeta.value = false
    }
  }

  async function setPluginEnabled(plugin: PluginStatusRow, enabled: boolean) {
    togglingIds.value = { ...togglingIds.value, [plugin.id]: true }
    try {
      const res = await runtime.request<PluginEnabledResponse>(
        `/api/v1/plugins/${encodeURIComponent(plugin.id)}/enabled`,
        {
          method: 'POST',
          body: JSON.stringify({ enabled }),
          signal: AbortSignal.timeout(MUTATION_TIMEOUT_MS),
        },
      )
      overview.value = {
        status_rows: res.status_rows,
        selection_source: res.selection_source,
        mutable: res.mutable,
        api_version: res.api_version,
        app_version: res.app_version,
        hot_reload_available: res.hot_reload_available,
        reload_status: res.reload_status,
        restart_required: res.restart_required,
        sidecar_restart_required: res.sidecar_restart_required,
      }
      const actionLabel = enabled ? '已启用' : '已禁用'
      const suffix = res.reloading
        ? '，正在重新加载'
        : res.restart_required
          ? '，重启服务后生效'
          : ''
      runtime.pushToast(`${actionLabel}「${plugin.name}」${suffix}`, 'success')
      void runtime.refreshRuntimeInfo()
    } catch (error) {
      runtime.pushToast(`${enabled ? '启用' : '禁用'}「${plugin.name}」失败：${errorText(error)}`, 'error')
      void fetchInstalled()
    } finally {
      const next = { ...togglingIds.value }
      delete next[plugin.id]
      togglingIds.value = next
    }
  }

  async function installDependencies(plugin: PluginStatusRow) {
    startingDepIds.value = { ...startingDepIds.value, [plugin.id]: true }
    try {
      const res = await runtime.request<PluginTaskStartResponse>(
        `/api/v1/plugins/${encodeURIComponent(plugin.id)}/dependencies/install`,
        {
          method: 'POST',
          signal: AbortSignal.timeout(MUTATION_TIMEOUT_MS),
        },
      )
      if (res.task?.id) {
        dependencyTaskIds.value = { ...dependencyTaskIds.value, [plugin.id]: res.task.id }
      }
      void tasksStore.fetchSnapshot()
      runtime.pushToast(
        res.already_running
          ? `「${plugin.name}」的依赖安装任务已在运行中`
          : `已启动「${plugin.name}」依赖安装任务`,
        'info',
      )
      return res.task
    } catch (error) {
      runtime.pushToast(`启动依赖安装失败：${errorText(error)}`, 'error')
      return undefined
    } finally {
      const next = { ...startingDepIds.value }
      delete next[plugin.id]
      startingDepIds.value = next
    }
  }

  async function removePlugin(plugin: PluginStatusRow): Promise<boolean> {
    removingIds.value = { ...removingIds.value, [plugin.id]: true }
    try {
      const res = await runtime.request<PluginDeleteResponse>(
        `/api/v1/plugins/${encodeURIComponent(plugin.id)}`,
        {
          method: 'DELETE',
          signal: AbortSignal.timeout(MUTATION_TIMEOUT_MS),
        },
      )
      if (res.cleanup_warning) {
        runtime.pushToast(`已卸载「${plugin.name}」（提示：${res.cleanup_warning}）`, 'warning', 5200)
      } else {
        runtime.pushToast(
          `已卸载「${plugin.name}」${res.reloading ? '，正在重新加载' : ''}`,
          'success',
        )
      }
      await fetchInstalled()
      if (registryLoaded.value) {
        void fetchRegistry()
      }
      void runtime.refreshRuntimeInfo()
      return true
    } catch (error) {
      runtime.pushToast(`卸载「${plugin.name}」失败：${errorText(error)}`, 'error')
      return false
    } finally {
      const next = { ...removingIds.value }
      delete next[plugin.id]
      removingIds.value = next
    }
  }

  async function installFromRegistry(plugin: RegistryPluginRow, version?: string) {
    startingInstallIds.value = { ...startingInstallIds.value, [plugin.id]: true }
    try {
      const body: Record<string, unknown> = {
        plugin_id: plugin.id,
        include_beta: includeBeta.value,
      }
      if (version) {
        body.version = version
      }
      const res = await runtime.request<PluginTaskStartResponse>('/api/v1/plugins/registry/install', {
        method: 'POST',
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(MUTATION_TIMEOUT_MS),
      })
      if (res.task?.id) {
        registryTaskIds.value = { ...registryTaskIds.value, [plugin.id]: res.task.id }
      }
      void tasksStore.fetchSnapshot()
      const verb = plugin.action === 'update' ? '更新' : '安装'
      runtime.pushToast(
        res.already_running
          ? `「${plugin.name}」已有${verb}任务在运行中`
          : `已开始${verb}「${plugin.name}」${plugin.target_version ? ` v${plugin.target_version}` : ''}`,
        'info',
      )
      return res.task
    } catch (error) {
      runtime.pushToast(`启动插件安装失败：${errorText(error)}`, 'error')
      return undefined
    } finally {
      const next = { ...startingInstallIds.value }
      delete next[plugin.id]
      startingInstallIds.value = next
    }
  }

  function scheduleRefresh(includeCatalog: boolean) {
    window.clearTimeout(refreshTimer)
    refreshTimer = window.setTimeout(() => {
      void fetchInstalled()
      if (includeCatalog && registryLoaded.value) {
        void fetchRegistry()
      }
    }, 320)
  }

  function handleEnvelope(envelope: EventEnvelope, transport: string) {
    if (transport === 'Snapshot') return
    if (envelope.type === 'runtime.reloaded') {
      scheduleRefresh(true)
      return
    }
    if (
      envelope.source === 'task_manager' &&
      (envelope.type === 'task.completed' ||
        envelope.type === 'task.failed' ||
        envelope.type === 'task.cancelled')
    ) {
      const taskId = envelope.task_id ?? ''
      const title = typeof envelope.payload?.title === 'string' ? envelope.payload.title : ''
      const isTrackedDep = Object.values(dependencyTaskIds.value).includes(taskId)
      const isTrackedReg = Object.values(registryTaskIds.value).includes(taskId)
      const isPluginTaskTitle =
        title.startsWith('安装插件依赖 ·') || title.startsWith('下载或更新插件 ·')

      if (isTrackedDep || isTrackedReg || isPluginTaskTitle) {
        scheduleRefresh(true)
        if (envelope.type === 'task.completed') {
          runtime.pushToast(`${title || '插件任务'}已完成`, 'success')
        } else if (envelope.type === 'task.failed') {
          const err = typeof envelope.payload?.error === 'string' ? envelope.payload.error : ''
          runtime.pushToast(`${title || '插件任务'}失败${err ? `：${err}` : ''}`, 'error', 5200)
        }
      }
    }
  }

  function bind() {
    if (!unsubscribe) {
      unsubscribe = runtime.subscribeEvents((event, transport) => handleEnvelope(event, transport))
    }
    watch(
      () => [runtime.ready, runtime.isDesktopBackend] as const,
      ([isReady, isDesktop]) => {
        if (isReady && isDesktop) {
          void fetchInstalled()
        } else if (!isReady) {
          overview.value = null
          registry.value = null
          registryLoaded.value = false
        }
      },
      { immediate: true },
    )
  }

  bind()

  return {
    overview,
    plugins,
    registry,
    registryPlugins,
    registryLoaded,
    loadingInstalled,
    installedError,
    loadingRegistry,
    registryError,
    includeBeta,
    savingBeta,
    mutable,
    restartRequired,
    sidecarRestartRequired,
    reloading,
    enabledCount,
    issueCount,
    updatableCount,
    togglingIds,
    removingIds,
    startingDepIds,
    startingInstallIds,
    getDependencyTask,
    getRegistryTask,
    fetchInstalled,
    fetchRegistry,
    setIncludeBeta,
    setPluginEnabled,
    installDependencies,
    removePlugin,
    installFromRegistry,
  }
})
