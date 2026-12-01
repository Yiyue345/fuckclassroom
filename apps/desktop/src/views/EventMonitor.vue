<script setup lang="ts">
import { ref } from 'vue'
import { errorText } from '../bridge'
import { useLabStore } from '../store'
import type { Transport } from '../store'

const lab = useLabStore()
const issue = ref('')
const loading = ref(false)

const sourceLabel: Record<string, string> = {
  task_manager: '任务管理器',
  plugin_runtime: '插件运行时',
}

const transportLabel: Record<Transport, string> = {
  Event: 'Event',
  Channel: 'Channel',
  Snapshot: '快照恢复',
}

async function snapshot() {
  issue.value = ''
  loading.value = true
  try {
    await lab.loadSnapshot()
  } catch (error) {
    issue.value = errorText(error)
  } finally {
    loading.value = false
  }
}

function formatTime(iso: string) {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleTimeString('zh-CN', { hour12: false })
}
</script>

<template>
  <section class="panel" aria-labelledby="events-title">
    <div class="panel-heading">
      <div>
        <h2 id="events-title">Rust Event Hub 实时监视器</h2>
        <p>验证 Sidecar 经 Internal Host Bridge 推送的跨代事件序列与快照恢复</p>
      </div>
      <button type="button" class="primary" :disabled="!lab.ready || loading" @click="snapshot">
        {{ loading ? '拉取中…' : '拉取快照恢复' }}
      </button>
    </div>

    <div class="kpi-grid">
      <div class="kpi-card">
        <span>Tauri Event 接收数</span>
        <strong>{{ lab.counts.Event }}</strong>
      </div>
      <div class="kpi-card">
        <span>Tauri Channel 流接收数</span>
        <strong>{{ lab.counts.Channel }}</strong>
      </div>
      <div class="kpi-card">
        <span>当前内存去重事件数</span>
        <strong>{{ lab.events.length }}</strong>
      </div>
    </div>

    <p v-if="issue" class="error-text" role="alert">{{ issue }}</p>

    <div class="table-scroll">
      <table class="matrix events-table">
        <thead>
          <tr>
            <th scope="col">序号</th>
            <th scope="col">事件类型 / 时间</th>
            <th scope="col">来源</th>
            <th scope="col">运行代次</th>
            <th scope="col">传输通道</th>
            <th scope="col">会话 ID</th>
            <th scope="col">任务与负载（Payload）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!lab.events.length">
            <td colspan="7" class="empty-cell">
              暂无事件记录。请前往「插件隔离实验室」触发演示后台任务或点击重载插件。
            </td>
          </tr>
          <tr v-for="{ event, transports } in lab.events" :key="event.sequence">
            <td><strong>#{{ event.sequence }}</strong></td>
            <td>
              <strong>{{ event.type }}</strong>
              <span class="detail-note">{{ formatTime(event.timestamp) }}</span>
            </td>
            <td>
              <span class="pill pill-neutral">{{ sourceLabel[event.source] ?? event.source }}</span>
            </td>
            <td>Gen {{ event.runtime_generation }}</td>
            <td>
              <span class="transport-list">
                <span
                  v-for="item in transports"
                  :key="item"
                  class="pill"
                  :class="item === 'Channel' ? 'pill-primary' : item === 'Event' ? 'pill-pass' : 'pill-warn'"
                >
                  {{ transportLabel[item] }}
                </span>
              </span>
            </td>
            <td><code :title="event.session_id">{{ event.session_id.slice(0, 8) }}…</code></td>
            <td>
              <code>{{ JSON.stringify(event.payload) }}</code>
              <span v-if="event.task_id" class="detail-note">任务 ID：{{ event.task_id }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
