import { THEME_TOKENS } from '@fuckclassroom/plugin-ui-sdk'
import type { Theme, ThemeConfig } from '@fuckclassroom/plugin-ui-sdk'
import { Channel, invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { defineStore } from 'pinia'
import { ref, shallowRef } from 'vue'
import { errorText, hostRequest } from './bridge'
import type { EventEnvelope, SidecarConfig } from './bridge'

export type Transport = 'Event' | 'Channel' | 'Snapshot'
export type ObservedEvent = { event: EventEnvelope; transports: Transport[] }
const MAX_EVENTS = 256

export const useLabStore = defineStore('lab', () => {
  const config = shallowRef<SidecarConfig>()
  const theme = ref<Theme>('light')
  const generation = ref<number>()
  const connectionError = ref('')
  const ready = ref(false)
  const events = shallowRef<ObservedEvent[]>([])
  const counts = ref({ Event: 0, Channel: 0 })
  let unlisten: (() => void) | undefined

  function setTheme(next: Theme) {
    theme.value = next
    document.documentElement.dataset.theme = next
  }

  function getTheme(): ThemeConfig {
    const styles = getComputedStyle(document.documentElement)
    return {
      theme: theme.value,
      tokens: Object.fromEntries(THEME_TOKENS.map((name) => [name, styles.getPropertyValue(name).trim()])),
    }
  }

  function accept(batch: EventEnvelope[], transport: Transport) {
    const merged = new Map(events.value.map((row) => [row.event.sequence, row]))
    for (const event of batch) {
      if (event.schema_version !== 1 || event.session_id !== config.value?.sessionId) continue
      if (transport !== 'Snapshot') counts.value[transport]++
      const row = merged.get(event.sequence)
      const transports = row?.transports ?? []
      if (!transports.includes(transport)) merged.set(event.sequence, { event, transports: [...transports, transport] })
      if (event.type === 'runtime.reloaded') {
        generation.value = Math.max(generation.value ?? 0, event.runtime_generation)
      }
    }
    events.value = [...merged.values()].sort((a, b) => b.event.sequence - a.event.sequence).slice(0, MAX_EVENTS)
  }

  async function loadSnapshot() {
    accept(await invoke<EventEnvelope[]>('get_event_snapshot'), 'Snapshot')
  }

  async function connect() {
    connectionError.value = ''
    ready.value = false
    unlisten?.()
    unlisten = undefined
    try {
      const sidecar = await invoke<SidecarConfig>('get_sidecar_config')
      if (config.value?.sessionId !== sidecar.sessionId) {
        events.value = []
        counts.value = { Event: 0, Channel: 0 }
        generation.value = undefined
      }
      config.value = sidecar
      const health = await hostRequest<{ runtime_generation: number; session_id: string }>(sidecar, '/api/v1/health')
      if (health.session_id !== sidecar.sessionId) throw new Error('Sidecar 会话 ID 与启动握手不一致')
      generation.value = health.runtime_generation
      const proof = await invoke<{ ok: boolean; secret: string }>('privileged_host_probe')
      if (!proof.ok || proof.secret !== 'HOST_ONLY_CAPABILITY') throw new Error('主窗口高权限 IPC 探针校验失败')
      Object.defineProperty(window, '__FC_HOST_SECRET__', {
        value: proof.secret, configurable: true,
      })
      unlisten = await listen<EventEnvelope>('fc://event', (message) => accept([message.payload], 'Event'))
      const onEvent = new Channel<EventEnvelope>((message) => accept([message], 'Channel'))
      await invoke('subscribe_event_channel', { onEvent })
      await loadSnapshot()
      ready.value = true
    } catch (error) {
      disconnect()
      connectionError.value = errorText(error)
    }
  }

  function disconnect() {
    unlisten?.()
    unlisten = undefined
    ready.value = false
    config.value = undefined
  }

  function request<T>(path: string, init?: RequestInit): Promise<T> {
    if (!config.value) throw new Error('Sidecar 尚未连接')
    return hostRequest<T>(config.value, path, init)
  }

  return {
    config, theme, ready, connectionError, generation, events, counts,
    setTheme, getTheme, connect, disconnect, loadSnapshot, request,
  }
})
