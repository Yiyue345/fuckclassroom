<script setup lang="ts">
import { diagnostics } from '../preferences'
import { computed, onActivated, onDeactivated, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { errorText } from '../bridge'
import type { ManagedDirKind } from '../bridge'
import MicroSlotBar from '../components/MicroSlotBar.vue'
import { useRuntimeStore } from '../stores/runtime'
import { usePluginHostStore } from '../stores/pluginHost'
import { useTasksStore } from '../stores/tasks'

const runtime = useRuntimeStore()
const tasks = useTasksStore()
const router = useRouter()

const plugins = usePluginHostStore()
type Overview = {
  courses:{id:string;title:string;teacher:string}[]
  live_lessons:{course_id:string;lesson_id:string;course_title:string;lesson_title:string}[]
  file_summary:{count:number}
  session:{is_logged_in:boolean}
  from_cache?: boolean
}
const CLASSROOM_AUTH_TASK_TITLES = new Set([
  '恢复课程录播登录',
  '课程录播登录',
  '验证课程录播会话',
])
const running = computed(() => tasks.tasks.filter(task => task.status === 'running'))
const hasRunningClassroomAuth = computed(() =>
  tasks.tasks.some(task => task.status === 'running' && CLASSROOM_AUTH_TASK_TITLES.has(task.title)),
)
const overview = ref<Overview>()
const overviewError = ref('')
const active = ref(false)
let overviewAbort: AbortController | undefined

onActivated(() => { active.value = true })
onDeactivated(() => {
  active.value = false
  overviewAbort?.abort()
})

async function loadOverview(abort?: AbortController) {
  overviewAbort?.abort()
  const controller = abort ?? new AbortController()
  overviewAbort = controller
  overviewError.value = ''
  try {
    const result = await runtime.request<Overview>('/api/v1/plugins/classroom/overview', {
      signal: controller.signal,
    })
    if (!controller.signal.aborted) {
      overview.value = result
      overviewError.value = ''
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      if (!overview.value?.courses.length) {
        overviewError.value = errorText(error)
      }
    }
  } finally {
    if (overviewAbort === controller) {
      overviewAbort = undefined
    }
  }
}

watch(
  [active, () => runtime.ready, () => runtime.generation, () => plugins.hasPage('classroom')],
  async ([visible, ready, generation, enabled], previous, cleanup) => {
    if (!ready || !enabled || generation !== previous[2]) overview.value = undefined
    if (!visible || !ready || !enabled) return
    const abort = new AbortController()
    cleanup(() => abort.abort())
    await loadOverview(abort)
  },
)

watch(hasRunningClassroomAuth, (runningNow, wasRunning, cleanup) => {
  if (!wasRunning || runningNow) return
  if (!active.value || !runtime.ready || !plugins.hasPage('classroom')) return
  const abort = new AbortController()
  cleanup(() => abort.abort())
  void loadOverview(abort)
})

const busyAction = ref<string>('')
const actionError = ref('')
const copiedKey = ref('')

const uptimeLabel = computed(() => {
  const sec = runtime.health?.uptime_seconds
  if (typeof sec !== 'number') return '—'
  if (sec < 60) return `${Math.max(1, Math.round(sec))} 秒`
  const mins = Math.floor(sec / 60)
  const rem = Math.round(sec % 60)
  return `${mins} 分 ${rem} 秒`
})

const installerBadge = computed(() => {
  const mode = runtime.runtimeInfo?.installer_mode
  if (mode === 'uv') return 'uv 托管引擎'
  if (mode === 'pip') return 'pip 开发回退'
  return runtime.bootstrap.uvPath ? 'uv 就绪' : '待检测'
})

const managedPathRows = computed(() => {
  const paths = runtime.runtimeInfo?.paths
  return [
    { key: 'data', label: '数据目录', value: paths?.data_dir || runtime.bootstrap.dataDir || '—', dirKind: 'data' as ManagedDirKind },
    { key: 'plugins', label: '插件目录', value: paths?.plugins_dir || '—', dirKind: 'plugins' as ManagedDirKind },
    { key: 'models', label: '模型目录', value: paths?.models_dir || '—', dirKind: 'models' as ManagedDirKind },
    { key: 'logs', label: '日志目录', value: paths?.logs_dir || runtime.bootstrap.logsDir || '—', dirKind: 'logs' as ManagedDirKind },
    { key: 'uv_cache', label: 'uv 缓存目录', value: paths?.uv_cache_dir || '—', dirKind: null },
    { key: 'python', label: 'Python 解释器', value: runtime.runtimeInfo?.python_executable || runtime.bootstrap.pythonExecutable || '—', dirKind: null },
    { key: 'uv_bin', label: 'uv 可执行文件', value: runtime.runtimeInfo?.uv_path || runtime.bootstrap.uvPath || '未配置（使用 pip 回退）', dirKind: null },
  ]
})

async function runAction(name: string, task: () => Promise<void>) {
  actionError.value = ''
  busyAction.value = name
  try {
    await task()
  } catch (error) {
    actionError.value = errorText(error)
    runtime.pushToast(actionError.value, 'error')
  } finally {
    busyAction.value = ''
  }
}

function launchDemoTask(shouldFail = false) {
  return runAction(shouldFail ? 'demo-fail' : 'demo-ok', async () => {
    await tasks.startDemoTask({
      title: shouldFail ? 'Phase 1 异常回滚测试任务' : 'Phase 1 实时事件闭环演示任务',
      steps: 6,
      step_delay_ms: 420,
      should_fail: shouldFail,
      notify: true,
    })
  })
}

function reloadBackend() {
  return runAction('reload', async () => {
    await runtime.triggerReload()
  })
}

function testNotification() {
  return runAction('notify', async () => {
    await runtime.sendTestNotification()
  })
}

async function copyPath(key: string, value: string) {
  if (!value || value === '—') return
  try {
    await navigator.clipboard.writeText(value)
    copiedKey.value = key
    window.setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1800)
  } catch {
    // Ignore clipboard failure.
  }
}

async function openDir(kind: ManagedDirKind) {
  try {
    await runtime.openManagedDir(kind)
  } catch (error) {
    runtime.pushToast(`无法打开目录：${errorText(error)}`, 'error')
  }
}
</script>

<template>
  <div class="overview-page">
    <section v-if="plugins.hasPage('classroom')" class="sec">
      <div v-for="live in overview?.live_lessons" :key="live.course_id + '/' + live.lesson_id" class="live-strip">
        <div>
          <span class="live-state">直播中</span><strong>{{ live.course_title }}</strong>
          <div class="row-sub">{{ live.lesson_title }}</div>
        </div>
        <button class="primary" @click="router.push({path:'/plugin/classroom',query:{course_id:live.course_id,lesson_id:live.lesson_id}})">进入课堂</button>
      </div>
      <div v-if="overview?.courses.length" class="sec-head">
        <h2 class="sec-title">我的课程</h2>
        <span v-if="overview?.from_cache" class="overview-cache-hint">本地缓存</span>
      </div>
      <p v-if="overviewError && !overview?.courses.length" class="inline-alert">{{ overviewError }}</p>
      <div v-if="overview?.courses.length" class="course-grid">
        <button v-for="course in overview?.courses.slice(0,8)" :key="course.id" class="course-tile"
          @click="router.push({path:'/plugin/classroom',query:{course_id:course.id}})">
          <strong class="course-name">{{ course.title }}</strong><span v-if="course.teacher" class="course-meta">{{ course.teacher }}</span>
        </button>
      </div>
    </section>
    <section v-else class="sec">
      <div class="sec-head"><h2 class="sec-title">常用功能</h2><button class="btn-ghost" @click="router.push('/plugins')">管理插件</button></div>
      <div class="list-group">
        <button v-for="item in plugins.navItems" :key="item.id" class="list-row" @click="router.push('/plugin/'+item.plugin_id)">{{ item.label }}</button>
        <button v-if="!plugins.navItems.length" class="list-row" @click="router.push('/plugins')">添加插件</button>
      </div>
    </section>
    <section v-if="running.length" class="sec">
      <div class="sec-head"><h2 class="sec-title">正在进行</h2><button class="btn-ghost" @click="router.push('/tasks')">全部任务</button></div>
      <div class="list-group">
        <button v-for="task in running" :key="task.id" class="list-row" @click="router.push('/tasks')">
          <strong class="row-main">{{ task.title }}</strong>
          <span class="overview-progress">
            <span class="task-progress-track"><span class="task-progress-fill" :style="{width:task.progress + '%'}" /></span>
          </span>
          {{ task.progress }}%
        </button>
      </div>
    </section>
    <MicroSlotBar slot-name="overview.actions" />
    <details v-if="diagnostics"><summary>运行状态与诊断</summary>
    <section class="metric-strip" aria-label="核心运行指标">
      <article class="metric-tile">
        <div class="metric-top">
          <span class="metric-label">本地后端 Sidecar</span>
          <span class="status-pill" :class="runtime.ready ? 'tone-green' : 'tone-amber'">
            {{ runtime.ready ? '在线' : '连接中' }}
          </span>
        </div>
        <strong class="metric-value">Gen {{ runtime.generation ?? '—' }}</strong>
        <p class="metric-sub">
          PID {{ runtime.health?.pid ?? '—' }} · 已运行 {{ uptimeLabel }}
        </p>
      </article>

      <article class="metric-tile">
        <div class="metric-top">
          <span class="metric-label">Python 托管运行时</span>
          <span class="status-pill" :class="runtime.runtimeInfo?.installer_mode === 'uv' ? 'tone-primary' : 'tone-neutral'">
            {{ installerBadge }}
          </span>
        </div>
        <strong class="metric-value">{{ runtime.runtimeInfo?.python_version ? `Python ${runtime.runtimeInfo.python_version}` : '—' }}</strong>
        <p class="metric-sub">
          模式：{{ runtime.bootstrap.runtimeMode === 'bundled' ? '独立打包托管' : '开发工作区' }}
        </p>
      </article>

      <article class="metric-tile">
        <div class="metric-top">
          <span class="metric-label">插件运行时</span>
          <span class="status-pill tone-neutral">v{{ runtime.runtimeInfo?.app_version ?? '0.3.0' }}</span>
        </div>
        <strong class="metric-value">
          {{ runtime.runtimeInfo?.plugins_summary.enabled ?? 0 }}
          <span class="metric-denom">/ {{ runtime.runtimeInfo?.plugins_summary.total ?? 0 }}</span>
        </strong>
        <p class="metric-sub">
          外部插件 {{ runtime.runtimeInfo?.plugins_summary.external ?? 0 }} 个 · 热重载就绪
        </p>
      </article>

      <article class="metric-tile clickable" @click="router.push('/tasks')">
        <div class="metric-top">
          <span class="metric-label">实时任务队列</span>
          <span class="status-pill" :class="tasks.runningCount > 0 ? 'tone-primary' : 'tone-green'">
            {{ tasks.runningCount > 0 ? `${tasks.runningCount} 进行中` : '空闲' }}
          </span>
        </div>
        <strong class="metric-value">{{ tasks.tasks.length }}</strong>
        <p class="metric-sub">
          成功 {{ runtime.runtimeInfo?.tasks_summary.succeeded ?? tasks.succeededCount }} ·
          异常 {{ (runtime.runtimeInfo?.tasks_summary.failed ?? 0) + (runtime.runtimeInfo?.tasks_summary.cancelled ?? 0) }}
        </p>
      </article>
    </section>

    <div v-if="actionError" class="inline-alert" role="alert">
      <span>{{ actionError }}</span>
      <button type="button" class="btn-ghost" @click="actionError = ''">关闭</button>
    </div>



    <div class="overview-grid">
      <section class="card" aria-labelledby="controls-heading">
        <div class="card-head">
          <div>
            <h2 id="controls-heading">桌面闭环控制与联调</h2>
            <p>验证真实 TaskManager 事件流、跨代热重载、系统通知与托盘进程回收。</p>
          </div>
          <button
            type="button"
            class="btn-subtle"
            :disabled="!runtime.ready"
            @click="runtime.refreshRuntimeInfo"
          >
            刷新状态
          </button>
        </div>

        <div class="action-grid">
          <div class="action-row">
            <div class="action-copy">
              <strong>实时任务事件闭环</strong>
              <span>经由真实 TaskManager → Host Bridge → Event Hub 推送进度、日志与终态通知。</span>
            </div>
            <div class="action-btns">
              <button
                type="button"
                class="primary"
                :disabled="!runtime.ready || !runtime.isDesktopBackend || !!busyAction"
                @click="launchDemoTask(false)"
              >
                {{ busyAction === 'demo-ok' ? '启动中…' : '发起演示任务' }}
              </button>
              <button
                type="button"
                class="btn-subtle"
                :disabled="!runtime.ready || !runtime.isDesktopBackend || !!busyAction"
                @click="launchDemoTask(true)"
              >
                失败态测试
              </button>
            </div>
          </div>

          <div class="action-row">
            <div class="action-copy">
              <strong>应用热重载验证</strong>
              <span>平滑切换 FastAPI 代次而不中断事件通道与运行中任务。</span>
            </div>
            <div class="action-btns">
              <button
                type="button"
                :disabled="!runtime.ready || !runtime.isDesktopBackend || !!busyAction"
                @click="reloadBackend"
              >
                {{ busyAction === 'reload' ? '重载中…' : '触发热重载' }}
              </button>
            </div>
          </div>

          <div class="action-row">
            <div class="action-copy">
              <strong>原生系统通知</strong>
              <span>测试桌面通知权限；窗口隐藏到托盘时关键任务完成将自动推送提醒。</span>
            </div>
            <div class="action-btns">
              <button
                type="button"
                :disabled="!!busyAction"
                @click="testNotification"
              >
                发送测试通知
              </button>
            </div>
          </div>


        </div>

        <div class="card-foot">
          <div class="foot-meta">
            <span>事件统计：Event {{ runtime.counts.Event }} · Channel {{ runtime.counts.Channel }}</span>
            <span v-if="runtime.runtimeInfo?.last_reload_error" class="text-danger">
              上次重载错误：{{ runtime.runtimeInfo.last_reload_error }}
            </span>
          </div>
          <div class="action-btns">
            <button type="button" class="btn-subtle" @click="runtime.restartSidecar">重启 Sidecar</button>
            <button type="button" class="btn-danger-outline" @click="runtime.quitApp">彻底退出应用</button>
          </div>
        </div>
      </section>

      <section class="card" aria-labelledby="paths-heading">
        <div class="card-head">
          <div>
            <h2 id="paths-heading">托管目录与运行时清单</h2>
            <p>所有配置、插件、模型与缓存均按 ADR-06 规范隔离存放，升级安装包不丢失数据。</p>
          </div>
        </div>

        <dl class="path-list">
          <div v-for="row in managedPathRows" :key="row.key" class="path-item">
            <dt>{{ row.label }}</dt>
            <dd>
              <code class="path-code" :title="row.value">{{ row.value }}</code>
              <div class="path-actions">
                <button
                  v-if="row.dirKind"
                  type="button"
                  class="btn-micro"
                  @click="openDir(row.dirKind)"
                >
                  打开
                </button>
                <button
                  type="button"
                  class="btn-micro"
                  :disabled="row.value === '—'"
                  @click="copyPath(row.key, row.value)"
                >
                  {{ copiedKey === row.key ? '已复制' : '复制' }}
                </button>
              </div>
            </dd>
          </div>
        </dl>
      </section>
    </div>
    </details>
  </div>
</template>
<style scoped>
summary { cursor:pointer; padding:12px 0 }
</style>
