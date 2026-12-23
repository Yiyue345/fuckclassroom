<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useRuntimeStore } from '../stores/runtime'

type DevSourceSnapshot = {
  dev_mode: boolean
  academic_source: 'real' | 'mock'
  mock_server: { reachable: boolean }
}

const runtime = useRuntimeStore()
const router = useRouter()

const available = ref(false)
const source = ref<'real' | 'mock'>('real')
const mockReachable = ref(false)

async function refresh() {
  if (!import.meta.env.DEV || runtime.bootstrap.runtimeMode === 'bundled') {
    available.value = false
    return
  }
  if (!runtime.ready || !runtime.isDesktopBackend) return
  try {
    const data = await runtime.request<DevSourceSnapshot>('/api/v1/dev/data-source')
    available.value = Boolean(data.dev_mode)
    source.value = data.academic_source === 'mock' ? 'mock' : 'real'
    mockReachable.value = Boolean(data.mock_server?.reachable)
  } catch {
    available.value = false
  }
}

watch(
  () => [runtime.ready, runtime.generation] as const,
  ([ready]) => {
    if (ready) void refresh()
  },
  { immediate: true },
)

const unsubscribe = runtime.subscribeEvents((event, transport) => {
  if (transport === 'Snapshot') return
  if (event.type === 'runtime.reloaded') void refresh()
})

onMounted(() => {
  if (runtime.ready) void refresh()
})
onUnmounted(unsubscribe)
</script>

<template>
  <button
    v-if="available"
    type="button"
    class="tb-dev-btn"
    :class="{ 'is-mock': source === 'mock', 'is-offline': source === 'mock' && !mockReachable }"
    title="切换数据源"
    @click="router.push('/dev-source')"
  >
    <span v-if="source === 'mock'" class="tb-dev-dot" />
    <span>{{ source === 'mock' ? '模拟源' : '实际源' }}</span>
  </button>
</template>

<style scoped>
.tb-dev-btn {
  height: 30px;
  padding: 0 8px;
  border: none;
  border-radius: var(--radius-xs);
  background: transparent;
  color: var(--text-muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 110ms ease, color 110ms ease;
}
.tb-dev-btn:hover {
  background: var(--surface-hover);
  color: var(--text);
}
.tb-dev-btn:active {
  background: var(--surface-pressed);
}
.tb-dev-btn.is-mock {
  color: var(--amber);
}
.tb-dev-btn.is-offline {
  color: var(--red);
}
.tb-dev-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex-shrink: 0;
}
</style>
