import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch } from 'vue'
import { errorText } from '../bridge'
import type { DemoTaskOptions, EventEnvelope, TaskLogEntry, TaskRecord } from '../bridge'
import { useRuntimeStore } from './runtime'

export type TaskFilter = 'all' | 'running' | 'succeeded' | 'ended_other'

const MAX_LOGS_PER_TASK = 200

export const useTasksStore = defineStore('tasks', () => {
  const runtime = useRuntimeStore()
  const tasks = shallowRef<TaskRecord[]>([])
  const loading = ref(false)
  const loadError = ref('')
  const filter = ref<TaskFilter>('all')
  const cancellingIds = ref<Record<string, boolean>>({})

  let unsubscribe: (() => void) | undefined

  const runningCount = computed(() => tasks.value.filter((item) => item.status === 'running').length)
  const succeededCount = computed(() => tasks.value.filter((item) => item.status === 'succeeded').length)
  const failedOrCancelledCount = computed(
    () => tasks.value.filter((item) => item.status === 'failed' || item.status === 'cancelled').length,
  )

  const filteredTasks = computed(() => {
    if (filter.value === 'all') return tasks.value
    if (filter.value === 'running') return tasks.value.filter((item) => item.status === 'running')
    if (filter.value === 'succeeded') return tasks.value.filter((item) => item.status === 'succeeded')
    return tasks.value.filter((item) => item.status === 'failed' || item.status === 'cancelled')
  })

  function sortTasks(list: TaskRecord[]): TaskRecord[] {
    const active: TaskRecord[] = []
    const finished: TaskRecord[] = []
    for (const item of list) {
      if (item.status === 'running') active.push(item)
      else finished.push(item)
    }
    finished.sort((a, b) => (b.updated_at || b.created_at).localeCompare(a.updated_at || a.created_at))
    return [...active, ...finished]
  }

  function upsertTask(patch: Partial<TaskRecord> & { id: string }, newLog?: TaskLogEntry) {
    const index = tasks.value.findIndex((item) => item.id === patch.id)
    const nextList = [...tasks.value]
    if (index === -1) {
      const created: TaskRecord = {
        id: patch.id,
        title: patch.title ?? '后台任务',
        status: patch.status ?? 'running',
        progress: patch.progress ?? 0,
        message: patch.message ?? '准备开始',
        result_url: patch.result_url ?? null,
        error: patch.error ?? null,
        created_at: patch.created_at ?? '',
        updated_at: patch.updated_at ?? '',
        detail_progress: patch.detail_progress ?? null,
        detail_message: patch.detail_message ?? null,
        cancel_requested: patch.cancel_requested ?? false,
        cancelled_at: patch.cancelled_at ?? null,
        logs: newLog ? [newLog] : patch.logs ?? [],
      }
      nextList.unshift(created)
    } else {
      const existing = nextList[index]
      let logs = existing.logs
      if (newLog) {
        const last = logs[logs.length - 1]
        if (!last || last.timestamp !== newLog.timestamp || last.message !== newLog.message) {
          logs = [...logs.slice(-(MAX_LOGS_PER_TASK - 1)), newLog]
        }
      }
      nextList[index] = {
        ...existing,
        ...patch,
        logs,
      }
    }
    tasks.value = sortTasks(nextList)
  }

  function handleEnvelope(envelope: EventEnvelope) {
    if (envelope.source !== 'task_manager' || !envelope.task_id) return
    const p = envelope.payload
    const id = envelope.task_id

    if (envelope.type === 'task.log') {
      const entry = p.entry as TaskLogEntry | undefined
      if (entry && typeof entry.message === 'string') {
        upsertTask(
          {
            id,
            title: typeof p.title === 'string' ? p.title : undefined,
          },
          entry,
        )
      }
      return
    }

    if (
      envelope.type === 'task.created' ||
      envelope.type === 'task.progress' ||
      envelope.type === 'task.completed' ||
      envelope.type === 'task.failed' ||
      envelope.type === 'task.cancelled'
    ) {
      const statusFromType =
        envelope.type === 'task.completed'
          ? 'succeeded'
          : envelope.type === 'task.failed'
            ? 'failed'
            : envelope.type === 'task.cancelled'
              ? 'cancelled'
              : undefined

      upsertTask({
        id,
        title: typeof p.title === 'string' ? p.title : undefined,
        status: typeof p.status === 'string' ? p.status : statusFromType,
        progress: typeof p.progress === 'number' ? p.progress : undefined,
        message: typeof p.message === 'string' ? p.message : undefined,
        detail_progress: typeof p.detail_progress === 'number' || p.detail_progress === null ? p.detail_progress : undefined,
        detail_message: typeof p.detail_message === 'string' || p.detail_message === null ? p.detail_message : undefined,
        result_url: typeof p.result_url === 'string' || p.result_url === null ? p.result_url : undefined,
        error: typeof p.error === 'string' || p.error === null ? p.error : undefined,
        cancel_requested: typeof p.cancel_requested === 'boolean' ? p.cancel_requested : undefined,
        created_at: typeof p.created_at === 'string' ? p.created_at : undefined,
        updated_at: typeof p.updated_at === 'string' ? p.updated_at : undefined,
      })

      if (
        envelope.type === 'task.completed' ||
        envelope.type === 'task.failed' ||
        envelope.type === 'task.cancelled'
      ) {
        delete cancellingIds.value[id]
        void runtime.refreshRuntimeInfo()
      }
    }
  }

  async function fetchSnapshot() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loading.value = true
    loadError.value = ''
    try {
      const data = await runtime.request<{ tasks: TaskRecord[] }>('/api/v1/tasks')
      tasks.value = sortTasks(data.tasks ?? [])
    } catch (error) {
      loadError.value = errorText(error)
    } finally {
      loading.value = false
    }
  }

  async function startDemoTask(options?: DemoTaskOptions) {
    const result = await runtime.request<{ ok: boolean; task: TaskRecord }>('/api/v1/diagnostics/demo-task', {
      method: 'POST',
      body: JSON.stringify(options ?? {}),
    })
    if (result.task) {
      upsertTask(result.task)
    }
    runtime.pushToast(`已启动任务：${result.task?.title ?? '演示任务'}`, 'info')
    return result.task
  }

  async function cancelTask(taskId: string) {
    cancellingIds.value = { ...cancellingIds.value, [taskId]: true }
    try {
      const result = await runtime.request<{ ok: boolean; task: TaskRecord }>(
        `/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`,
        { method: 'POST' },
      )
      if (result.task) upsertTask(result.task)
      runtime.pushToast('已发送任务取消请求', 'warning')
    } catch (error) {
      delete cancellingIds.value[taskId]
      runtime.pushToast(`取消失败：${errorText(error)}`, 'error')
    }
  }

  function bind() {
    if (!unsubscribe) {
      unsubscribe = runtime.subscribeEvents((event) => handleEnvelope(event))
    }
    watch(
      () => [runtime.ready, runtime.isDesktopBackend] as const,
      ([isReady, isDesktop]) => {
        if (isReady && isDesktop) {
          void fetchSnapshot()
        } else if (!isReady) {
          tasks.value = []
        }
      },
      { immediate: true },
    )
  }

  bind()

  return {
    tasks,
    filteredTasks,
    filter,
    loading,
    loadError,
    cancellingIds,
    runningCount,
    succeededCount,
    failedOrCancelledCount,
    fetchSnapshot,
    startDemoTask,
    cancelTask,
  }
})
