<script setup lang="ts">
import { computed, ref } from 'vue'
import type { MicroSlotInvokeResponse, PluginMicroSlot } from '../bridge'
import { usePluginHostStore } from '../stores/pluginHost'
import { useRuntimeStore } from '../stores/runtime'
import ConfirmDialog from './ConfirmDialog.vue'

const props = withDefaults(
  defineProps<{
    slotName: string
    contextParams?: Record<string, unknown>
    label?: string
    compact?: boolean
  }>(),
  {
    contextParams: undefined,
    label: '',
    compact: false,
  },
)

const emit = defineEmits<{
  invoked: [payload: { slot: PluginMicroSlot; response: MicroSlotInvokeResponse }]
}>()

const runtime = useRuntimeStore()
const pluginHost = usePluginHostStore()

const pendingConfirmSlot = ref<PluginMicroSlot | null>(null)

const slots = computed(() => pluginHost.getMicroSlots(props.slotName))

async function executeSlot(slot: PluginMicroSlot) {
  const response = await pluginHost.invokeMicroSlot(
    slot.plugin_id,
    slot.id,
    props.contextParams,
  )
  if (response) {
    emit('invoked', { slot, response })
  }
}

function handleSlotClick(slot: PluginMicroSlot) {
  if (pluginHost.isSlotInvoking(slot.plugin_id, slot.id) || !runtime.ready) return
  if (slot.confirm) {
    pendingConfirmSlot.value = slot
    return
  }
  void executeSlot(slot)
}

async function confirmSlotExecution() {
  const target = pendingConfirmSlot.value
  if (!target) return
  await executeSlot(target)
  pendingConfirmSlot.value = null
}
</script>

<template>
  <div
    v-if="slots.length"
    class="micro-slot-bar"
    :class="{ 'is-compact': compact }"
    role="toolbar"
    :aria-label="label || '插件快捷操作'"
  >
    <span v-if="label" class="micro-slot-label">{{ label }}</span>
    <div class="micro-slot-pills">
      <button
        v-for="slot in slots"
        :key="`${slot.plugin_id}:${slot.id}`"
        type="button"
        class="micro-slot-pill"
        :disabled="!runtime.ready || pluginHost.isSlotInvoking(slot.plugin_id, slot.id)"
        :title="`来自插件 ${slot.plugin_id}（${slot.rpc_method}）`"
        @click="handleSlotClick(slot)"
      >
        <span
          v-if="pluginHost.isSlotInvoking(slot.plugin_id, slot.id)"
          class="pulse-dot"
          aria-hidden="true"
        />
        <span>{{ pluginHost.isSlotInvoking(slot.plugin_id, slot.id) ? '执行中…' : slot.label }}</span>
      </button>
    </div>

    <ConfirmDialog
      :open="pendingConfirmSlot !== null"
      :title="pendingConfirmSlot ? `确认执行「${pendingConfirmSlot.label}」` : '确认操作'"
      :message="pendingConfirmSlot?.confirm || ''"
      :detail="pendingConfirmSlot ? `来源插件：${pendingConfirmSlot.plugin_id} · RPC：${pendingConfirmSlot.rpc_method}` : ''"
      confirm-text="确认执行"
      cancel-text="取消"
      :busy="Boolean(pendingConfirmSlot && pluginHost.isSlotInvoking(pendingConfirmSlot.plugin_id, pendingConfirmSlot.id))"
      @confirm="confirmSlotExecution"
      @cancel="pendingConfirmSlot = null"
    />
  </div>
</template>
