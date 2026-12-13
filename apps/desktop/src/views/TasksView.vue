<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { taskResult } from '../taskResult'
import type { TaskRecord } from '../bridge'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'
import type { TaskFilter } from '../stores/tasks'

const router = useRouter()
function goBack() {
  const previous = window.history.state?.back
  if (typeof previous === 'string' && previous.startsWith('/') && !previous.startsWith('//') && router.resolve(previous).matched.length) router.back()
  else void router.push('/overview')
}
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

function statusMeta(task: TaskRecord): { label: string; tone: string } {
  if (task.status === 'running') {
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
    const created = await tasks.startDemoTask({
      title: '后台实时进度演示任务',
      steps: 8,
      step_delay_ms: 450,
      notify: true,
    })
    if (created?.id) {
      expandedLogs.value = { ...expandedLogs.value, [created.id]: true }
    }
  } finally {
    launching.value = false
  }
}
</script>

<template>
  <div class="tasks-page">
    <section class="card" aria-labelledby="tasks-heading">
      <div class="tasks-toolbar">
        <div class="segmented" role="tablist" aria-label="任务状态筛选">
          <button
            v-for="tab in filterTabs"
            :key="tab.id"
            type="button"
            role="tab"
            class="segmented-item"
            :class="{ active: tasks.filter === tab.id }"
            :aria-selected="tasks.filter === tab.id"
            @click="tasks.filter = tab.id"
          >
            {{ tab.label }}
            <span v-if="tab.id === 'running' && tasks.runningCount" class="seg-badge">{{ tasks.runningCount }}</span>
          </button>
        </div>

        <div class="action-btns">
          <button class="btn-subtle" @click="goBack">返回上一页</button>
          <button
            type="button"
            class="btn-subtle"
            :disabled="tasks.loading || !runtime.ready"
            @click="tasks.fetchSnapshot"
          >
            {{ tasks.loading ? '同步中…' : '刷新快照' }}
          </button>
          <button
            type="button"
            class="primary"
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
        <h3 id="tasks-heading">暂无匹配的任务记录</h3>
        <p>插件后台任务（下载、转写、提取、选课监控或演示任务）启动后会在此实时推送进度与日志。</p>
      </div>

      <ul v-else class="task-list">
        <li v-for="task in tasks.filteredTasks" :key="task.id" class="task-item">
          <div class="task-head">
            <div class="task-title-group">
              <span class="status-pill" :class="statusMeta(task).tone">
                <span v-if="task.status === 'running' && !task.cancel_requested" class="pulse-dot" />
                {{ statusMeta(task).label }}
              </span>
              <strong class="task-title">{{ task.title }}</strong>
              <code class="task-id" :title="task.id">{{ task.id.slice(0, 8) }}</code>
            </div>

            <div class="task-controls">
              <button v-if="taskResult(task.result_url)" class="btn-subtle btn-compact"
                @click="router.push(taskResult(task.result_url)!)">查看结果</button>
              <button v-if="task.logs.length" class="btn-subtle btn-compact" @click="copyLogs(task)">复制日志</button>
              <span class="task-percent">{{ task.progress }}%</span>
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
                @click="toggleLogs(task.id)"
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

          <div v-if="expandedLogs[task.id]" class="task-logs">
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
