<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import type { PluginStatusRow, RegistryPluginRow, TaskRecord } from '../bridge'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { usePluginHostStore } from '../stores/pluginHost'
import { usePluginsStore } from '../stores/plugins'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'

const runtime = useRuntimeStore()
const pluginsStore = usePluginsStore()
const pluginHost = usePluginHostStore()
const tasksStore = useTasksStore()
const router = useRouter()

type ActiveTab = 'installed' | 'marketplace'
type InstalledFilter = 'all' | 'enabled' | 'attention' | 'external'

const activeTab = ref<ActiveTab>('installed')
const installedFilter = ref<InstalledFilter>('all')
const searchQuery = ref('')
const expandedDeps = ref<Record<string, boolean>>({})
const uninstallTarget = ref<PluginStatusRow | null>(null)
const triggeringReload = ref(false)

const normalizedQuery = computed(() => searchQuery.value.trim().toLowerCase())

const uploading = ref(false)
async function installZip(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || uploading.value) return
  if (!file.name.toLowerCase().endsWith('.zip') || file.size > 50 * 1024 * 1024) {
    runtime.pushToast('请选择不超过 50 MB 的 ZIP 文件', 'error')
    return
  }
  if (!window.confirm('安装本地插件 ' + file.name + '？请确认来源可信。')) return
  uploading.value = true
  try {
    const result = await runtime.request<{name:string}>('/api/v1/plugins/install-upload', {
      method:'POST', body:file, signal:AbortSignal.timeout(120000),
    })
    runtime.pushToast(result.name + ' 已安装，默认停用', 'success')
    await pluginsStore.fetchInstalled()
  } catch (error) {
    runtime.pushToast(String(error), 'error')
  } finally { uploading.value = false }
}

const filteredInstalled = computed(() => {
  const q = normalizedQuery.value
  return pluginsStore.plugins.filter((item) => {
    if (installedFilter.value === 'external' && item.builtin) return false
    if (installedFilter.value === 'enabled' && !item.current_enabled && !item.desired_enabled) {
      return false
    }
    if (
      installedFilter.value === 'attention' &&
      !item.dependency_issue &&
      item.compatible &&
      !item.restart_required &&
      !item.sidecar_restart_required &&
      !item.missing_optional_dependencies.length
    ) {
      return false
    }
    if (!q) return true
    return (
      item.name.toLowerCase().includes(q) ||
      item.id.toLowerCase().includes(q) ||
      item.description.toLowerCase().includes(q) ||
      item.source_label.toLowerCase().includes(q)
    )
  })
})

const filteredRegistry = computed(() => {
  const q = normalizedQuery.value
  return pluginsStore.registryPlugins.filter((item) => {
    if (!q) return true
    return (
      item.name.toLowerCase().includes(q) ||
      item.id.toLowerCase().includes(q) ||
      item.summary.toLowerCase().includes(q) ||
      item.publisher.toLowerCase().includes(q)
    )
  })
})

const selectionSourceHint = computed(() => {
  const source = pluginsStore.overview?.selection_source
  if (source === 'environment') return '当前由环境变量 FUCKCLASSROOM_PLUGINS 锁定插件列表，启停与安装操作为只读状态。'
  if (source === 'argument') return '当前由启动参数锁定插件列表，启停与安装操作为只读状态。'
  return '当前插件配置处于只读模式。'
})

const uninstallDetail = computed(() => {
  const target = uninstallTarget.value
  if (!target) return ''
  const parts: string[] = [`插件 ID：${target.id}（v${target.version}）`]
  if (target.dependents.length) {
    parts.push(`以下插件依赖此插件，卸载后可能无法正常工作：${target.dependents.join('、')}`)
  }
  return parts.join('\n')
})

function isTaskRunning(task: TaskRecord | undefined): boolean {
  return Boolean(task && task.status === 'running')
}

function toggleDepDetails(pluginId: string) {
  expandedDeps.value = {
    ...expandedDeps.value,
    [pluginId]: !expandedDeps.value[pluginId],
  }
}

function handleEnableToggle(plugin: PluginStatusRow, event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  void pluginsStore.setPluginEnabled(plugin, checked)
}

function handleBetaToggle(event: Event) {
  const checked = (event.target as HTMLInputElement).checked
  void pluginsStore.setIncludeBeta(checked)
}

async function confirmUninstall() {
  const target = uninstallTarget.value
  if (!target) return
  const ok = await pluginsStore.removePlugin(target)
  if (ok) {
    uninstallTarget.value = null
  }
}

async function handleReloadOrRestart() {
  triggeringReload.value = true
  try {
    if (pluginsStore.sidecarRestartRequired || !pluginsStore.overview?.hot_reload_available) {
      await runtime.restartSidecar()
    } else {
      await runtime.triggerReload()
    }
  } finally {
    triggeringReload.value = false
  }
}

function compatibilityTone(severity: string): string {
  if (severity === 'error') return 'tone-red'
  if (severity === 'warning') return 'tone-amber'
  return 'tone-green'
}

function registryActionLabel(item: RegistryPluginRow): string {
  if (pluginsStore.startingInstallIds[item.id]) return '准备中…'
  if (item.action === 'install') return `安装 v${item.target_version}`
  if (item.action === 'update') return `更新至 v${item.target_version}`
  if (item.action === 'installed') return '已是最新'
  return '暂不可用'
}

function canInstallOrUpdate(item: RegistryPluginRow): boolean {
  if (!pluginsStore.mutable) return false
  if (pluginsStore.startingInstallIds[item.id]) return false
  if (isTaskRunning(pluginsStore.getRegistryTask(item.id))) return false
  if (item.action === 'install') return true
  if (item.action === 'update') return !item.update_blocked
  return false
}

function canToggleEnable(plugin: PluginStatusRow): boolean {
  if (!pluginsStore.mutable || plugin.locked) return false
  if (pluginsStore.togglingIds[plugin.id]) return false
  if (isTaskRunning(pluginsStore.getDependencyTask(plugin))) return false
  if (!plugin.desired_enabled && (!plugin.compatible || plugin.dependency_issue)) return false
  return true
}

function switchTab(tab: ActiveTab) {
  activeTab.value = tab
  if (tab === 'marketplace' && !pluginsStore.registryLoaded && !pluginsStore.loadingRegistry) {
    void pluginsStore.fetchRegistry()
  }
}

watch(
  () => runtime.ready,
  (ready) => {
    if (ready && runtime.isDesktopBackend) {
      if (!pluginsStore.overview && !pluginsStore.loadingInstalled) {
        void pluginsStore.fetchInstalled()
      }
      if (activeTab.value === 'marketplace' && !pluginsStore.registryLoaded && !pluginsStore.loadingRegistry) {
        void pluginsStore.fetchRegistry()
      }
    }
  },
)

onMounted(() => {
  if (runtime.ready && runtime.isDesktopBackend) {
    void pluginsStore.fetchInstalled()
  }
})
</script>

<template>
  <div class="plugins-page">
    <!-- Runtime / Reload Status Banners -->
    <div v-if="pluginsStore.reloading" class="status-banner tone-primary" role="status">
      <div class="status-banner-copy">
        <span class="pulse-dot" />
        <span>插件运行时正在热重载，完成后列表与功能状态将自动刷新…</span>
      </div>
    </div>

    <div v-else-if="pluginsStore.restartRequired" class="status-banner tone-amber" role="status">
      <div class="status-banner-copy">
        <strong>部分插件变更尚未生效</strong>
        <span>存在启停状态与当前运行代次不一致的插件，触发热重载或重启后端后即可应用。</span>
      </div>
      <button
        type="button"
        class="btn-compact primary"
        :disabled="triggeringReload || !runtime.ready"
        @click="handleReloadOrRestart"
      >
        {{ triggeringReload ? '执行中…' : (!pluginsStore.sidecarRestartRequired && pluginsStore.overview?.hot_reload_available ? '立即热重载' : '重启 Sidecar') }}
      </button>
    </div>

    <div v-if="!pluginsStore.mutable" class="status-banner tone-neutral" role="note">
      <div class="status-banner-copy">
        <span>{{ selectionSourceHint }}</span>
      </div>
    </div>

    <div v-if="pluginsStore.overview?.reload_status?.last_error" class="inline-alert" role="alert">
      <span>上次插件热重载错误：{{ pluginsStore.overview.reload_status.last_error }}</span>
    </div>

    <!-- Workspace Toolbar Card -->
    <section class="card plugins-workspace">
      <div class="plugins-toolbar">
        <div class="segmented" role="tablist" aria-label="插件管理视图切换">
          <button
            type="button"
            role="tab"
            class="segmented-item"
            :class="{ active: activeTab === 'installed' }"
            :aria-selected="activeTab === 'installed'"
            @click="switchTab('installed')"
          >
            已安装插件
            <span class="seg-badge">{{ pluginsStore.plugins.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            class="segmented-item"
            :class="{ active: activeTab === 'marketplace' }"
            :aria-selected="activeTab === 'marketplace'"
            @click="switchTab('marketplace')"
          >
            插件市场
            <span v-if="pluginsStore.updatableCount" class="seg-badge">
              {{ pluginsStore.updatableCount }} 可更新
            </span>
          </button>
        </div>

        <div class="plugins-toolbar-right">
          <label v-if="activeTab === 'installed' && pluginsStore.mutable" class="btn-subtle">
            {{ uploading ? '正在安装…' : '安装本地 ZIP' }}
            <input hidden type="file" accept=".zip" :disabled="uploading" @change="installZip" />
          </label>
          <div class="search-field">
            <svg class="search-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="11" cy="11" r="7.5" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <input
              v-model="searchQuery"
              type="search"
              class="search-input"
              :placeholder="activeTab === 'installed' ? '搜索已安装插件…' : '搜索市场插件、发布者…'"
              aria-label="搜索插件"
            >
          </div>

          <template v-if="activeTab === 'installed'">
            <button
              type="button"
              class="btn-subtle"
              :disabled="pluginsStore.loadingInstalled || !runtime.ready"
              @click="pluginsStore.fetchInstalled()"
            >
              {{ pluginsStore.loadingInstalled ? '刷新中…' : '刷新状态' }}
            </button>
          </template>

          <template v-else>
            <label class="beta-toggle" title="启用后可浏览并安装处于 Beta 通道的测试版本">
              <span class="beta-toggle-label">Beta 通道</span>
              <span class="switch">
                <input
                  type="checkbox"
                  :checked="pluginsStore.includeBeta"
                  :disabled="pluginsStore.savingBeta || pluginsStore.loadingRegistry || !runtime.ready"
                  @change="handleBetaToggle"
                >
                <span class="switch-track" aria-hidden="true" />
              </span>
            </label>
            <button
              type="button"
              class="btn-subtle"
              :disabled="pluginsStore.loadingRegistry || !runtime.ready"
              @click="pluginsStore.fetchRegistry({ refresh: true })"
            >
              {{ pluginsStore.loadingRegistry ? '同步中…' : '刷新目录' }}
            </button>
          </template>
        </div>
      </div>

      <!-- TAB 1: INSTALLED PLUGINS -->
      <div v-if="activeTab === 'installed'" class="plugins-tab-body">
        <div class="plugins-subbar">
          <div class="filter-pills" role="group" aria-label="插件状态过滤">
            <button
              type="button"
              class="filter-pill"
              :class="{ active: installedFilter === 'all' }"
              @click="installedFilter = 'all'"
            >
              全部 ({{ pluginsStore.plugins.length }})
            </button>
            <button
              type="button"
              class="filter-pill"
              :class="{ active: installedFilter === 'enabled' }"
              @click="installedFilter = 'enabled'"
            >
              已启用 ({{ pluginsStore.enabledCount }})
            </button>
            <button
              type="button"
              class="filter-pill"
              :class="{ active: installedFilter === 'attention' }"
              @click="installedFilter = 'attention'"
            >
              待处理 ({{ pluginsStore.issueCount }})
            </button>
            <button class="segmented-item" :class="{ active: installedFilter === 'external' }"
              @click="installedFilter = 'external'">外部插件</button>
          </div>
          <span v-if="pluginsStore.overview" class="plugins-meta-caption">
            Plugin API v{{ pluginsStore.overview.api_version }} · App v{{ pluginsStore.overview.app_version }}
          </span>
        </div>

        <div v-if="pluginsStore.installedError" class="inline-alert" role="alert">
          <span>加载已安装插件失败：{{ pluginsStore.installedError }}</span>
          <button type="button" class="btn-ghost" @click="pluginsStore.fetchInstalled()">重试</button>
        </div>

        <div v-if="pluginsStore.loadingInstalled && !pluginsStore.plugins.length" class="empty-state">
          <h3>正在加载插件清单…</h3>
          <p>正在检查本地插件兼容状态与依赖环境。</p>
        </div>

        <div v-else-if="!filteredInstalled.length" class="empty-state">
          <div class="empty-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />
            </svg>
          </div>
          <h3>没有匹配的插件</h3>
          <p>可以清除筛选关键字，或切换到「插件市场」浏览并安装新插件。</p>
        </div>

        <ul v-else class="plugin-list">
          <li
            v-for="plugin in filteredInstalled"
            :key="plugin.id"
            class="plugin-card"
            :class="{ 'is-disabled': !plugin.current_enabled && !plugin.desired_enabled }"
          >
            <div class="plugin-card-main">
              <div class="plugin-card-info">
                <div class="plugin-title-line">
                  <strong class="plugin-name">{{ plugin.name }}</strong>
                  <code class="plugin-version">v{{ plugin.version }}</code>
                  <code class="plugin-id">{{ plugin.id }}</code>
                  <span class="status-pill tone-neutral">
                    {{ plugin.builtin ? '内置' : (plugin.source_label || '外部') }}
                  </span>
                  <span v-if="plugin.isolated" class="status-pill tone-primary">进程隔离</span>
                  <span
                    v-if="plugin.sidecar_restart_required"
                    class="status-pill tone-amber"
                    title="原生扩展已更新，重启后台服务后生效"
                  >
                    需重启后端
                  </span>
                  <span v-else-if="plugin.restart_required" class="status-pill tone-amber">待生效</span>
                  <span
                    v-if="!plugin.compatible || plugin.compatibility_severity === 'warning'"
                    class="status-pill"
                    :class="compatibilityTone(plugin.compatibility_severity)"
                    :title="plugin.compatibility_message"
                  >
                    {{ plugin.compatibility_label || (plugin.compatible ? '兼容提示' : '不兼容') }}
                  </span>
                </div>

                <p class="plugin-desc">{{ plugin.description || '暂无插件说明' }}</p>

                <div
                  v-if="!plugin.compatible && plugin.compatibility_message"
                  class="plugin-notice tone-red"
                >
                  {{ plugin.compatibility_message }}
                </div>

                <div
                  v-if="plugin.missing_plugin_dependencies.length"
                  class="plugin-notice tone-red"
                >
                  缺少前置插件：{{ plugin.missing_plugin_dependencies.join('、') }}
                </div>

                <!-- Dependency Badges & Quick Install -->
                <div
                  v-if="plugin.dependencies.length || plugin.requires.length || plugin.dependents.length"
                  class="plugin-meta-row"
                >
                  <span
                    v-if="plugin.missing_required_dependencies.length"
                    class="status-pill tone-red"
                  >
                    缺少 {{ plugin.missing_required_dependencies.length }} 项必需依赖
                  </span>
                  <span
                    v-if="plugin.missing_optional_dependencies.length"
                    class="status-pill tone-amber"
                  >
                    缺少 {{ plugin.missing_optional_dependencies.length }} 项可选依赖
                  </span>
                  <span
                    v-if="
                      plugin.dependencies.length &&
                      !plugin.missing_required_dependencies.length &&
                      !plugin.missing_optional_dependencies.length
                    "
                    class="status-pill tone-green"
                  >
                    依赖已就绪 ({{ plugin.dependencies.length }})
                  </span>

                  <span v-if="plugin.requires.length" class="plugin-rel-tag">
                    前置：{{ plugin.requires.join(', ') }}
                  </span>
                  <span v-if="plugin.dependents.length" class="plugin-rel-tag">
                    被依赖：{{ plugin.dependents.join(', ') }}
                  </span>

                  <button
                    v-if="plugin.dependencies.length"
                    type="button"
                    class="btn-link-inline"
                    @click="toggleDepDetails(plugin.id)"
                  >
                    {{ expandedDeps[plugin.id] ? '收起依赖明细' : '查看依赖明细' }}
                  </button>
                </div>
              </div>

              <div class="plugin-card-actions">
                <button
                  v-if="plugin.current_enabled && pluginHost.hasPage(plugin.id)"
                  type="button"
                  class="btn-subtle btn-compact"
                  @click="router.push(`/plugin/${plugin.id}`)"
                >
                  打开界面
                </button>

                <button
                  v-if="plugin.missing_required_dependencies.length || plugin.missing_optional_dependencies.length"
                  type="button"
                  :class="plugin.missing_required_dependencies.length ? 'primary btn-compact' : 'btn-subtle btn-compact'"
                  :disabled="
                    pluginsStore.startingDepIds[plugin.id] ||
                    isTaskRunning(pluginsStore.getDependencyTask(plugin)) ||
                    !runtime.ready
                  "
                  @click="pluginsStore.installDependencies(plugin)"
                >
                  {{
                    pluginsStore.startingDepIds[plugin.id]
                      ? '启动中…'
                      : isTaskRunning(pluginsStore.getDependencyTask(plugin))
                        ? '安装依赖中…'
                        : '一键安装依赖'
                  }}
                </button>

                <button
                  v-if="!plugin.builtin"
                  type="button"
                  class="btn-danger-outline btn-compact"
                  :disabled="
                    !pluginsStore.mutable ||
                    pluginsStore.removingIds[plugin.id] ||
                    isTaskRunning(pluginsStore.getDependencyTask(plugin))
                  "
                  @click="uninstallTarget = plugin"
                >
                  {{ pluginsStore.removingIds[plugin.id] ? '卸载中…' : '卸载' }}
                </button>

                <div
                  class="plugin-switch-wrap"
                  :title="
                    plugin.locked
                      ? 'core_ui 为核心基础插件，不可禁用'
                      : !plugin.compatible
                        ? plugin.compatibility_message
                        : plugin.dependency_issue && !plugin.desired_enabled
                          ? '请先安装缺失的必需依赖后再启用'
                          : plugin.desired_enabled
                            ? '点击禁用插件'
                            : '点击启用插件'
                  "
                >
                  <label class="switch" :class="{ 'is-disabled': !canToggleEnable(plugin) }">
                    <input
                      type="checkbox"
                      :checked="plugin.desired_enabled"
                      :disabled="!canToggleEnable(plugin)"
                      :aria-label="`切换启用 ${plugin.name}`"
                      @change="handleEnableToggle(plugin, $event)"
                    >
                    <span class="switch-track" aria-hidden="true" />
                  </label>
                </div>
              </div>
            </div>

            <!-- Inline Dependency Install Progress -->
            <div
              v-if="pluginsStore.getDependencyTask(plugin) && (isTaskRunning(pluginsStore.getDependencyTask(plugin)) || pluginsStore.getDependencyTask(plugin)?.status === 'failed')"
              class="inline-task-bar"
              :class="{ 'is-failed': pluginsStore.getDependencyTask(plugin)?.status === 'failed' }"
            >
              <div class="inline-task-head">
                <span class="inline-task-msg">
                  {{ pluginsStore.getDependencyTask(plugin)?.message || '正在处理依赖…' }}
                </span>
                <div class="inline-task-right">
                  <span class="inline-task-pct">{{ pluginsStore.getDependencyTask(plugin)?.progress ?? 0 }}%</span>
                  <button
                    v-if="isTaskRunning(pluginsStore.getDependencyTask(plugin))"
                    type="button"
                    class="btn-micro"
                    :disabled="pluginsStore.getDependencyTask(plugin)?.cancel_requested"
                    @click="tasksStore.cancelTask(pluginsStore.getDependencyTask(plugin)!.id)"
                  >
                    取消
                  </button>
                  <button type="button" class="btn-micro" @click="router.push('/tasks')">
                    查看任务
                  </button>
                </div>
              </div>
              <div class="task-progress-track">
                <div
                  class="task-progress-fill"
                  :class="{ failed: pluginsStore.getDependencyTask(plugin)?.status === 'failed' }"
                  :style="{ width: `${Math.min(100, Math.max(0, pluginsStore.getDependencyTask(plugin)?.progress ?? 0))}%` }"
                />
              </div>
              <p v-if="pluginsStore.getDependencyTask(plugin)?.error" class="inline-task-err">
                {{ pluginsStore.getDependencyTask(plugin)?.error }}
              </p>
            </div>

            <!-- Expanded Dependency Table -->
            <div v-if="expandedDeps[plugin.id] && plugin.dependencies.length" class="dep-drawer">
              <div
                v-for="dep in plugin.dependencies"
                :key="`${plugin.id}-${dep.import_name}-${dep.label}`"
                class="dep-row"
              >
                <div class="dep-row-left">
                  <span
                    class="status-dot"
                    :class="dep.installed ? 'online' : dep.optional ? '' : 'error'"
                  />
                  <strong>{{ dep.label }}</strong>
                  <code class="dep-req">{{ dep.requirement || dep.import_name }}</code>
                  <span v-if="dep.optional" class="status-pill tone-neutral">可选</span>
                </div>
                <span class="dep-status-text">
                  {{
                    dep.skipped
                      ? '当前平台无需安装'
                      : dep.installed
                        ? (dep.version ? `已安装 v${dep.version}` : '已安装')
                        : '未安装'
                  }}
                </span>
              </div>
            </div>
          </li>
        </ul>
      </div>

      <!-- TAB 2: MARKETPLACE -->
      <div v-else class="plugins-tab-body">
        <div class="plugins-subbar">
          <div class="registry-source-info">
            <span class="status-pill" :class="pluginsStore.includeBeta ? 'tone-amber' : 'tone-neutral'">
              {{ pluginsStore.includeBeta ? '稳定 + Beta 通道' : '稳定版通道' }}
            </span>
            <code v-if="pluginsStore.registry?.registry_url" class="registry-url" :title="pluginsStore.registry.registry_url">
              {{ pluginsStore.registry.registry_url }}
            </code>
          </div>
          <span class="plugins-meta-caption">
            共 {{ filteredRegistry.length }} 个插件
          </span>
        </div>

        <div v-if="pluginsStore.registryError" class="inline-alert" role="alert">
          <span>加载插件市场目录失败：{{ pluginsStore.registryError }}</span>
          <button type="button" class="btn-ghost" @click="pluginsStore.fetchRegistry({ refresh: true })">重试</button>
        </div>

        <div v-if="pluginsStore.loadingRegistry && !pluginsStore.registryPlugins.length" class="empty-state">
          <h3>正在获取插件市场目录…</h3>
          <p>正在从官方 Registry 拉取插件索引并校验当前运行时兼容性。</p>
        </div>

        <div v-else-if="!filteredRegistry.length" class="empty-state">
          <div class="empty-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z" />
              <line x1="3" y1="6" x2="21" y2="6" />
              <path d="M16 10a4 4 0 0 1-8 0" />
            </svg>
          </div>
          <h3>{{ searchQuery ? '没有匹配的市场插件' : '暂无可浏览的市场插件' }}</h3>
          <p>
            {{ searchQuery ? '请尝试调整搜索关键词。' : '点击“刷新目录”重新拉取插件市场索引，或检查网络连接。' }}
          </p>
        </div>

        <div v-else class="market-grid">
          <article
            v-for="item in filteredRegistry"
            :key="item.id"
            class="market-card"
          >
            <div class="market-card-head">
              <div class="market-title-group">
                <div class="plugin-title-line">
                  <strong class="plugin-name">{{ item.name }}</strong>
                  <span v-if="item.official" class="status-pill tone-primary">官方</span>
                  <span v-if="item.channel === 'beta'" class="status-pill tone-amber">Beta</span>
                  <span v-if="item.signed" class="status-pill tone-green" title="已通过 Ed25519 签名验证">已签名</span>
                  <span
                    v-if="item.ui_support === 'desktop'"
                    class="status-pill tone-green"
                    title="提供桌面原生 UI 页面或微插槽扩展"
                  >
                    桌面原生 UI
                  </span>
                  <span
                    v-else-if="item.ui_support === 'headless_only'"
                    class="status-pill tone-amber"
                    title="该插件仅提供后台服务或 RPC 能力，无独立桌面界面"
                  >
                    仅无头服务
                  </span>
                  <span
                    v-else-if="item.ui_support === 'web'"
                    class="status-pill tone-neutral"
                  >
                    仅 Web 界面
                  </span>
                </div>
                <div class="market-subline">
                  <code class="plugin-id">{{ item.id }}</code>
                  <span v-if="item.publisher">· {{ item.publisher }}</span>
                  <span v-if="item.released_at">· {{ item.released_at.slice(0, 10) }}</span>
                </div>
              </div>
            </div>

            <p class="market-summary">{{ item.summary || '暂无功能简介' }}</p>

            <div class="market-meta-strip">
              <span v-if="item.target_version" class="market-ver">
                目标 <code>v{{ item.target_version }}</code>
              </span>
              <span v-if="item.installed_version" class="market-ver">
                已装 <code>v{{ item.installed_version }}</code>
              </span>
              <span
                v-if="item.compatibility_label"
                class="status-pill"
                :class="compatibilityTone(item.compatibility_severity)"
                :title="item.compatibility_message"
              >
                {{ item.compatibility_label }}
              </span>
            </div>

            <p
              v-if="item.compatibility_severity !== 'info' && item.compatibility_message"
              class="market-compat-note"
              :class="item.compatibility_severity === 'error' ? 'tone-red' : 'tone-amber'"
            >
              {{ item.compatibility_message }}
            </p>

            <p v-if="item.missing_plugin_dependencies.length" class="market-compat-note tone-amber">
              需要前置插件：{{ item.missing_plugin_dependencies.join('、') }}
            </p>

            <!-- Inline Registry Install Progress -->
            <div
              v-if="pluginsStore.getRegistryTask(item.id) && (isTaskRunning(pluginsStore.getRegistryTask(item.id)) || pluginsStore.getRegistryTask(item.id)?.status === 'failed')"
              class="inline-task-bar"
              :class="{ 'is-failed': pluginsStore.getRegistryTask(item.id)?.status === 'failed' }"
            >
              <div class="inline-task-head">
                <span class="inline-task-msg">
                  {{ pluginsStore.getRegistryTask(item.id)?.message || '正在下载安装…' }}
                </span>
                <div class="inline-task-right">
                  <span class="inline-task-pct">{{ pluginsStore.getRegistryTask(item.id)?.progress ?? 0 }}%</span>
                  <button
                    v-if="isTaskRunning(pluginsStore.getRegistryTask(item.id))"
                    type="button"
                    class="btn-micro"
                    :disabled="pluginsStore.getRegistryTask(item.id)?.cancel_requested"
                    @click="tasksStore.cancelTask(pluginsStore.getRegistryTask(item.id)!.id)"
                  >
                    取消
                  </button>
                </div>
              </div>
              <div class="task-progress-track">
                <div
                  class="task-progress-fill"
                  :class="{ failed: pluginsStore.getRegistryTask(item.id)?.status === 'failed' }"
                  :style="{ width: `${Math.min(100, Math.max(0, pluginsStore.getRegistryTask(item.id)?.progress ?? 0))}%` }"
                />
              </div>
              <p v-if="pluginsStore.getRegistryTask(item.id)?.error" class="inline-task-err">
                {{ pluginsStore.getRegistryTask(item.id)?.error }}
              </p>
            </div>

            <div class="market-card-foot">
              <div class="market-foot-left">
                <button
                  v-if="item.changelog_url && item.changelog_url.startsWith('https://')"
                  type="button"
                  class="btn-link-inline"
                  @click="runtime.openExternalUrl(item.changelog_url)"
                >
                  更新日志 ↗
                </button>
                <span v-else-if="item.required_plugins.length" class="plugin-rel-tag">
                  依赖：{{ item.required_plugins.join(', ') }}
                </span>
              </div>

              <button
                type="button"
                class="btn-compact"
                :class="item.action === 'install' || item.action === 'update' ? 'primary' : 'btn-subtle'"
                :disabled="!canInstallOrUpdate(item)"
                @click="pluginsStore.installFromRegistry(item)"
              >
                {{
                  isTaskRunning(pluginsStore.getRegistryTask(item.id))
                    ? '安装中…'
                    : registryActionLabel(item)
                }}
              </button>
            </div>
          </article>
        </div>
      </div>
    </section>

    <ConfirmDialog
      :open="uninstallTarget !== null"
      title="确认卸载插件"
      :message="uninstallTarget ? `确定要卸载插件「${uninstallTarget.name}」吗？插件文件将被安全移除，用户数据目录不受影响。` : ''"
      :detail="uninstallDetail"
      confirm-text="确认卸载"
      cancel-text="取消"
      tone="danger"
      :busy="Boolean(uninstallTarget && pluginsStore.removingIds[uninstallTarget.id])"
      @confirm="confirmUninstall"
      @cancel="uninstallTarget = null"
    />
  </div>
</template>
