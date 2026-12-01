<script setup lang="ts">
import { computed, ref } from 'vue'
import type { BootstrapPhase } from '../bridge'
import { useRuntimeStore } from '../stores/runtime'

const runtime = useRuntimeStore()
const copied = ref(false)
const showDetail = ref(false)

type StepDef = {
  id: BootstrapPhase
  label: string
  hint: string
}

const steps: StepDef[] = [
  { id: 'checking_runtime', label: '校验托管运行时', hint: '定位 Python 解释器与目录结构' },
  { id: 'provisioning_env', label: '准备核心环境', hint: '检查或离线同步核心依赖' },
  { id: 'starting_sidecar', label: '启动本地后端', hint: '完成随机端口绑定与安全握手' },
  { id: 'ready', label: '建立事件通道', hint: '拉取运行状态与任务快照' },
]

const phaseOrder: Record<BootstrapPhase, number> = {
  checking_runtime: 0,
  provisioning_env: 1,
  starting_sidecar: 2,
  ready: 3,
  failed: -1,
}

const currentIndex = computed(() => {
  const phase = runtime.bootstrap.phase
  if (phase === 'ready' && !runtime.ready) return 3
  return phaseOrder[phase] ?? 0
})

const isFailed = computed(() => runtime.bootstrap.phase === 'failed' || (!!runtime.connectionError && !runtime.ready && !runtime.syncing))

const displayProgress = computed(() => {
  if (isFailed.value) return Math.max(12, runtime.bootstrap.progress || 0)
  if (runtime.bootstrap.phase === 'ready' && !runtime.ready) return 92
  return Math.min(100, Math.max(6, runtime.bootstrap.progress || 10))
})

const headline = computed(() => {
  if (isFailed.value) return '本地后端未能正常启动'
  if (runtime.bootstrap.phase === 'ready' && !runtime.ready) return '正在连接桌面事件中心'
  return runtime.bootstrap.message || '正在准备桌面工作台…'
})

const subline = computed(() => {
  if (isFailed.value) return runtime.bootstrap.error || runtime.connectionError || '请查看日志目录定位启动原因'
  if (runtime.bootstrap.detail) return runtime.bootstrap.detail
  return runtime.bootstrap.runtimeMode === 'bundled'
    ? '首次启动将自动完成离线核心环境初始化，随后数秒内进入工作台。'
    : '开发工作区模式：正在连接本地虚拟环境并完成安全握手。'
})

function stepState(index: number): 'done' | 'active' | 'error' | 'pending' {
  if (isFailed.value) {
    if (index < currentIndex.value) return 'done'
    if (index === Math.max(0, currentIndex.value)) return 'error'
    return 'pending'
  }
  if (index < currentIndex.value) return 'done'
  if (index === currentIndex.value) return 'active'
  return 'pending'
}

async function copyDiagnostics() {
  const payload = [
    `Phase: ${runtime.bootstrap.phase}`,
    `Mode: ${runtime.bootstrap.runtimeMode}`,
    `AppRoot: ${runtime.bootstrap.appRoot}`,
    `LogsDir: ${runtime.bootstrap.logsDir}`,
    `Python: ${runtime.bootstrap.pythonExecutable ?? 'N/A'}`,
    `UV: ${runtime.bootstrap.uvPath ?? 'N/A'}`,
    `Error: ${runtime.bootstrap.error || runtime.connectionError || 'N/A'}`,
    runtime.bootstrap.detail ? `Detail:\n${runtime.bootstrap.detail}` : '',
  ]
    .filter(Boolean)
    .join('\n')

  try {
    await navigator.clipboard.writeText(payload)
    copied.value = true
    window.setTimeout(() => {
      copied.value = false
    }, 2000)
  } catch {
    // Clipboard unavailable.
  }
}

async function openLogs() {
  try {
    await runtime.openManagedDir('logs')
  } catch {
    // Ignore if unavailable.
  }
}
</script>

<template>
  <div class="bootstrap-backdrop" role="dialog" aria-modal="true" aria-labelledby="bootstrap-title">
    <div class="bootstrap-card" :class="{ 'is-failed': isFailed }">
      <header class="bootstrap-head">
        <div class="bootstrap-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <rect x="3" y="4" width="18" height="14" rx="2.5" />
            <path d="M8 21h8" />
            <path d="M12 18v3" />
            <path d="m9.5 11 2 2 3.5-4" />
          </svg>
        </div>
        <div class="bootstrap-brand">
          <strong>FuckClassroom</strong>
          <span>Desktop Runtime · {{ runtime.bootstrap.runtimeMode === 'bundled' ? '托管环境' : '开发模式' }}</span>
        </div>
        <span class="bootstrap-percent" aria-live="polite">{{ displayProgress }}%</span>
      </header>

      <div class="bootstrap-copy">
        <h2 id="bootstrap-title">{{ headline }}</h2>
        <p>{{ subline }}</p>
      </div>

      <div class="bootstrap-progress" role="progressbar" :aria-valuenow="displayProgress" aria-valuemin="0" aria-valuemax="100">
        <div class="bootstrap-progress-bar" :class="{ error: isFailed }" :style="{ width: `${displayProgress}%` }" />
      </div>

      <ol class="bootstrap-steps">
        <li v-for="(step, idx) in steps" :key="step.id" class="bootstrap-step" :class="`state-${stepState(idx)}`">
          <span class="step-indicator" aria-hidden="true">
            <svg v-if="stepState(idx) === 'done'" viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
              <path d="m3.5 8.5 3 3 6-6.5" />
            </svg>
            <svg v-else-if="stepState(idx) === 'error'" viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round">
              <path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5" />
            </svg>
            <span v-else class="step-dot" />
          </span>
          <div class="step-copy">
            <strong>{{ step.label }}</strong>
            <span>{{ step.hint }}</span>
          </div>
        </li>
      </ol>

      <div v-if="isFailed" class="bootstrap-error-box">
        <div class="bootstrap-error-actions">
          <button type="button" class="primary" @click="runtime.reconnect">重试启动</button>
          <button type="button" @click="openLogs">打开日志目录</button>
          <button type="button" class="btn-subtle" @click="copyDiagnostics">
            {{ copied ? '已复制诊断信息' : '复制诊断信息' }}
          </button>
          <button
            v-if="runtime.bootstrap.detail"
            type="button"
            class="btn-ghost"
            @click="showDetail = !showDetail"
          >
            {{ showDetail ? '收起日志' : '展开详情' }}
          </button>
        </div>
        <pre v-if="showDetail && runtime.bootstrap.detail" class="bootstrap-stderr">{{ runtime.bootstrap.detail }}</pre>
      </div>
    </div>
  </div>
</template>
