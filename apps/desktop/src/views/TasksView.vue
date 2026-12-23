<script setup lang="ts">
import { FcTabs } from '../../../../packages/ui-kit/src/components/FcTabs'
import { diagnostics } from '../preferences'
import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { taskResult } from '../taskResult'
import type { TaskRecord } from '../bridge'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'
import type { TaskFilter } from '../stores/tasks'

const router = useRouter()
async function copyLogs(task: TaskRecord) {
  try {
    await navigator.clipboard.writeText(task.logs.map(l => [l.timestamp,l.level,l.message].join(' ')).join('\n'))
    runtime.pushToast('日志已复制','success')
  } catch { runtime.pushToast('无法访问剪贴板','error') }
}
const runtime = useRuntimeStore()
const tasks = useTasksStore()

const expandedLogs = ref<Record<string, boolean>>({})
const launching = ref(false)

const filterTabs: { id: TaskFilter; label: string }[] = [
  { id: 'all', label: '全部' },
  { id: 'running', label: '进行中' },
  { id: 'succeeded', label: '已完成' },
  { id: 'ended_other', label: '失败 / 取消' },
]

function toggleLogs(taskId: string) {
  expandedLogs.value = {
    ...expandedLogs.value,
    [taskId]: !expandedLogs.value[taskId],
  }
}

const paused = ref<Record<string, boolean>>({})
const changingPause = ref<Record<string, boolean>>({})
const processingTask = (id: string) => `/api/v1/plugins/processing/tasks/${encodeURIComponent(id)}`
type ProcessingStatus = { task: { paused?: boolean } }

// Older plugins omit paused. Only offer the control after the owner confirms support.
watch(
  () => tasks.filteredTasks.filter(task =>
    task.status === 'running' && !task.cancel_requested && /^(批量)?提取文字 · /.test(task.title),
  ).map(task => task.id).join(','),
  (ids, _, onCleanup) => {
    paused.value = {}
    if (!ids) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    for (const id of ids.split(',')) {
      void runtime.request<ProcessingStatus>(processingTask(id), { signal: controller.signal })
        .then(({ task }) => {
          if (!controller.signal.aborted && typeof task.paused === 'boolean') paused.value[id] = task.paused
        })
        .catch(() => { /* The task may have finished or the plugin may be unavailable. */ })
    }
  },
  { immediate: true },
)

async function togglePause(id: string) {
  if (changingPause.value[id]) return
  changingPause.value[id] = true
  try {
    const { task } = await runtime.request<ProcessingStatus>(
      `${processingTask(id)}/pause?paused=${!paused.value[id]}`, { method: 'POST' },
    )
    if (typeof task.paused === 'boolean') paused.value[id] = task.paused
  } catch {
    runtime.pushToast('无法更改暂停状态，请刷新任务列表', 'error')
  } finally {
    delete changingPause.value[id]
  }
}

function statusMeta(task: TaskRecord): { label: string; tone: string } {
  if (task.status === 'running') {
    if (paused.value[task.id] && !task.cancel_requested) return { label: '暂停中', tone: 'tone-amber' }
    return task.cancel_requested
      ? { label: '取消中', tone: 'tone-amber' }
      : { label: '运行中', tone: 'tone-primary' }
  }
  if (task.status === 'succeeded') return { label: '已完成', tone: 'tone-green' }
  if (task.status === 'failed') return { label: '已失败', tone: 'tone-red' }
  if (task.status === 'cancelled') return { label: '已取消', tone: 'tone-neutral' }
  return { label: task.status, tone: 'tone-neutral' }
}

async function startQuickDemo() {
  launching.value = true
  try {
    await tasks.startDemoTask({
      title: '后台实时进度演示任务',
      steps: 8,
      step_delay_ms: 450,
      notify: true,
    })

  } finally {
    launching.value = false
  }
}
</script>

<template>
  <div class="tasks-page">
    <section aria-label="任务列表">
      <div class="tasks-toolbar">
        <FcTabs :items="filterTabs" :model-value="tasks.filter" @change="tasks.filter = $event as TaskFilter" />

        <div class="action-btns">

          <button
            type="button"
            class="btn-subtle"
            :disabled="tasks.loading || !runtime.ready"
            @click="tasks.fetchSnapshot"
          >
            {{ tasks.loading ? '同步中…' : '刷新' }}
          </button>
          <button
            type="button"
            v-if="diagnostics" class="primary"
            :disabled="launching || !runtime.ready || !runtime.isDesktopBackend"
            @click="startQuickDemo"
          >
            {{ launching ? '启动中…' : '+ 演示任务' }}
          </button>
        </div>
      </div>

      <p v-if="tasks.loadError" class="inline-alert" role="alert">{{ tasks.loadError }}</p>

      <div v-if="!tasks.filteredTasks.length" class="empty-state">
        <div class="empty-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="16" rx="2.5" />
            <path d="M8 10h8M8 14h5" />
          </svg>
        </div>
        <h3 id="tasks-heading">暂无任务</h3>

      </div>

      <ul v-else class="task-list">
        <li v-for="task in tasks.filteredTasks" :key="task.id" class="task-item" @click="toggleLogs(task.id)">

          <div class="task-head">
            <div class="task-title-group">
              <span class="status-pill" :class="statusMeta(task).tone">
                <span v-if="task.status === 'running' && !task.cancel_requested" class="pulse-dot" />
                {{ statusMeta(task).label }}
              </span>
              <strong class="task-title">{{ task.title }}</strong>
              <code v-if="diagnostics" class="task-id" :title="task.id">{{ task.id.slice(0, 8) }}</code>
            </div>

            <div class="task-controls" @click.stop>
              <button v-if="taskResult(task.result_url)" class="btn-subtle btn-compact"
                @click="router.push(taskResult(task.result_url)!)">查看结果</button>
              <button v-if="task.logs.length" class="btn-subtle btn-compact" @click="copyLogs(task)">复制日志</button>
              <span class="task-percent">{{ task.progress }}%</span>
              <button
                v-if="task.status === 'running' && paused[task.id] !== undefined && !task.cancel_requested"
                type="button"
                class="btn-subtle btn-compact"
                :disabled="changingPause[task.id]"
                @click="togglePause(task.id)"
              >
                {{ paused[task.id] ? '继续转写' : '暂停转写' }}
              </button>
              <button
                v-if="task.status === 'running'"
                type="button"
                class="btn-danger-outline btn-compact"
                :disabled="task.cancel_requested || tasks.cancellingIds[task.id]"
                @click="tasks.cancelTask(task.id)"
              >
                {{ task.cancel_requested || tasks.cancellingIds[task.id] ? '取消中…' : '取消任务' }}
              </button>
              <button
                type="button"
                class="btn-subtle btn-compact"
                :aria-expanded="!!expandedLogs[task.id]" @click="toggleLogs(task.id)"
              >
                {{ expandedLogs[task.id] ? '收起日志' : `日志 (${task.logs.length})` }}
              </button>
            </div>
          </div>

          <div class="task-progress-track" role="progressbar" :aria-valuenow="task.progress" aria-valuemin="0" aria-valuemax="100">
            <div
              class="task-progress-fill"
              :class="{
                done: task.status === 'succeeded',
                failed: task.status === 'failed',
                cancelled: task.status === 'cancelled',
              }"
              :style="{ width: `${Math.min(100, Math.max(0, task.progress))}%` }"
            />
          </div>

          <div class="task-meta">
            <span class="task-message">
              {{ task.message }}
              <template v-if="task.detail_message"> · {{ task.detail_message }}</template>
            </span>
            <span class="task-time">{{ task.updated_at || task.created_at }}</span>
          </div>

          <p v-if="task.error" class="task-error">{{ task.error }}</p>

          <div v-if="expandedLogs[task.id]" class="task-logs" @click.stop>
            <div v-if="!task.logs.length" class="task-log-empty">暂无日志条目</div>
            <div v-for="(entry, idx) in task.logs" :key="`${entry.timestamp}-${idx}`" class="task-log-row">
              <span class="log-time">{{ entry.timestamp }}</span>
              <span class="log-level" :class="`lvl-${entry.level}`">{{ entry.level.toUpperCase() }}</span>
              <span class="log-msg">{{ entry.message }}</span>
            </div>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>
