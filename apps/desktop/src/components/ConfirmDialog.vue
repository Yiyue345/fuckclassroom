<script setup lang="ts">
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { useRuntimeStore } from '../stores/runtime'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    message: string
    detail?: string
    confirmText?: string
    cancelText?: string
    tone?: 'primary' | 'danger'
    busy?: boolean
  }>(),
  {
    detail: '',
    confirmText: '确认',
    cancelText: '取消',
    tone: 'primary',
    busy: false,
  },
)

const emit = defineEmits<{
  confirm: []
  cancel: []
}>()

const runtime = useRuntimeStore()
const confirmBtnRef = ref<HTMLButtonElement | null>(null)
const cancelBtnRef = ref<HTMLButtonElement | null>(null)

let overlayAcquired = false

function syncOverlay(open: boolean) {
  if (open && !overlayAcquired) {
    overlayAcquired = true
    void runtime.setOverlayOpen(true)
  } else if (!open && overlayAcquired) {
    overlayAcquired = false
    void runtime.setOverlayOpen(false)
  }
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.open && !props.busy) {
    event.preventDefault()
    emit('cancel')
  }
}

function handleBackdropClick() {
  if (!props.busy) {
    emit('cancel')
  }
}

watch(
  () => props.open,
  async (isOpen) => {
    syncOverlay(isOpen)
    if (isOpen) {
      window.addEventListener('keydown', handleKeydown)
      await nextTick()
      if (props.tone === 'danger') {
        cancelBtnRef.value?.focus()
      } else {
        confirmBtnRef.value?.focus()
      }
    } else {
      window.removeEventListener('keydown', handleKeydown)
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  syncOverlay(false)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="modal-backdrop"
      role="presentation"
      @click.self="handleBackdropClick"
    >
      <div
        class="modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-dialog-title"
        aria-describedby="confirm-dialog-desc"
      >
        <header class="modal-head">
          <div class="modal-icon" :class="`tone-${tone}`" aria-hidden="true">
            <svg
              v-if="tone === 'danger'"
              viewBox="0 0 24 24"
              width="20"
              height="20"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
              <line x1="12" y1="9" x2="12" y2="13" />
              <line x1="12" y1="17" x2="12.01" y2="17" />
            </svg>
            <svg
              v-else
              viewBox="0 0 24 24"
              width="20"
              height="20"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <circle cx="12" cy="12" r="9.5" />
              <line x1="12" y1="8" x2="12" y2="12" />
              <line x1="12" y1="16" x2="12.01" y2="16" />
            </svg>
          </div>
          <div class="modal-head-copy">
            <h2 id="confirm-dialog-title">{{ title }}</h2>
            <p id="confirm-dialog-desc">{{ message }}</p>
          </div>
        </header>

        <div v-if="detail" class="modal-detail-box">
          {{ detail }}
        </div>

        <footer class="modal-actions">
          <button
            ref="cancelBtnRef"
            type="button"
            class="btn-subtle"
            :disabled="busy"
            @click="emit('cancel')"
          >
            {{ cancelText }}
          </button>
          <button
            ref="confirmBtnRef"
            type="button"
            :class="tone === 'danger' ? 'btn-danger-solid' : 'primary'"
            :disabled="busy"
            @click="emit('confirm')"
          >
            {{ busy ? '处理中…' : confirmText }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
