import type { Theme, ThemeConfig } from '@fuckclassroom/plugin-ui-sdk'
import { defineStore } from 'pinia'
import { computed } from 'vue'
import type { EventEnvelope, SidecarConfig } from './bridge'
import { useRuntimeStore } from './stores/runtime'
import type { ObservedEvent, Transport } from './stores/runtime'

export type { ObservedEvent, Transport }

/**
 * Compatibility facade for Phase 0 diagnostic lab views so they share the single
 * EventHub channel and Sidecar session owned by `useRuntimeStore`.
 */
export const useLabStore = defineStore('lab', () => {
  const runtime = useRuntimeStore()

  const config = computed<SidecarConfig | undefined>(() => runtime.config)
  const theme = computed<Theme>(() => runtime.theme)
  const generation = computed<number | undefined>({
    get: () => runtime.generation,
    set: (value) => {
      runtime.generation = value
    },
  })
  const connectionError = computed<string>(() => runtime.connectionError)
  const ready = computed<boolean>(() => runtime.ready)
  const events = computed<ObservedEvent[]>(() => runtime.events)
  const counts = computed(() => runtime.counts)

  function setTheme(next: Theme) {
    runtime.setTheme(next)
  }

  function getTheme(): ThemeConfig {
    return runtime.getTheme()
  }

  async function loadSnapshot() {
    await runtime.loadSnapshot()
  }

  async function connect() {
    await runtime.reconnect()
  }

  function disconnect() {
    // Lifecycle is owned by AppShell/useRuntimeStore.
  }

  function request<T>(path: string, init?: RequestInit): Promise<T> {
    return runtime.request<T>(path, init)
  }

  return {
    config,
    theme,
    ready,
    connectionError,
    generation,
    events,
    counts,
    setTheme,
    getTheme,
    connect,
    disconnect,
    loadSnapshot,
    request,
  }
})

export type { EventEnvelope }
