<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { useAccountsStore } from '../stores/accounts'
import { useRuntimeStore } from '../stores/runtime'

const runtime = useRuntimeStore()
const accounts = useAccountsStore()

const code = ref('')
const codeInputRef = ref<HTMLInputElement | null>(null)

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

const challenge = computed(() => accounts.activeChallenge)
const isOpen = computed(() => accounts.shouldShowChallengeModal)

const isSending = computed(
  () => accounts.challengeBusy === 'send' || challenge.value?.status === 'sending',
)
const isVerifying = computed(
  () => accounts.challengeBusy === 'verify' || challenge.value?.status === 'verifying',
)
const isCancelling = computed(
  () => accounts.challengeBusy === 'cancel' || challenge.value?.status === 'cancelled',
)
const isBusy = computed(() => isSending.value || isVerifying.value || isCancelling.value)

const statusBadge = computed(() => {
  const status = challenge.value?.status
  if (status === 'sending') return { label: '发送中', tone: 'tone-primary' }
  if (status === 'verifying') return { label: '验证中', tone: 'tone-primary' }
  if (status === 'cancelled') return { label: '已取消', tone: 'tone-neutral' }
  return { label: '等待输入', tone: 'tone-amber' }
})

const displayError = computed(
  () => accounts.challengeActionError || challenge.value?.error || '',
)

const sendButtonLabel = computed(() => {
  if (isSending.value) return '正在发送…'
  if (accounts.retryCountdown > 0) return `重新发送 (${accounts.retryCountdown}s)`
  return challenge.value?.mobile ? '重新发送动态码' : '发送短信动态码'
})

const canVerify = computed(() => !isBusy.value && code.value.trim().length > 0)

function handleCodeInput(event: Event) {
  const target = event.target as HTMLInputElement
  code.value = target.value.replace(/\s+/g, '')
}

async function handleVerify() {
  if (!canVerify.value) return
  const ok = await accounts.verifyChallengeCode(code.value)
  if (ok) {
    code.value = ''
  }
}

watch(
  isOpen,
  async (open) => {
    syncOverlay(open)
    if (open) {
      await nextTick()
      codeInputRef.value?.focus()
    }
  },
  { immediate: true },
)

watch(
  () => challenge.value?.id,
  () => {
    code.value = ''
  },
)

onUnmounted(() => {
  syncOverlay(false)
})
</script>

<template>
  <Teleport to="body">
    <div v-if="isOpen && challenge" class="modal-backdrop" role="presentation">
      <div
        class="modal-dialog modal-dialog-auth"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-challenge-title"
        aria-describedby="auth-challenge-desc"
      >
        <header class="modal-head">
          <div class="modal-icon tone-primary" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <rect x="3" y="11" width="18" height="10" rx="2" />
              <path d="M7 11V7a5 5 0 0 1 10 0v4" />
            </svg>
          </div>
          <div class="modal-head-copy">
            <div class="modal-title-row">
              <h2 id="auth-challenge-title">登录二次验证</h2>
              <span class="status-pill" :class="statusBadge.tone">
                <span v-if="isSending || isVerifying" class="pulse-dot" />
                {{ statusBadge.label }}
              </span>
            </div>
            <p id="auth-challenge-desc">
              {{ challenge.system || '统一身份认证' }} 请求短信 / 动态码验证以继续后台登录流程。
            </p>
          </div>
        </header>

        <div class="auth-challenge-body">
          <div class="auth-challenge-info">
            <div class="auth-info-line">
              <span class="auth-info-label">当前状态</span>
              <span class="auth-info-value">{{ challenge.message || '需要短信动态码才能继续登录' }}</span>
            </div>
            <div v-if="challenge.mobile" class="auth-info-line">
              <span class="auth-info-label">接收号码</span>
              <code class="auth-info-code">{{ challenge.mobile }}</code>
            </div>
          </div>

          <div v-if="displayError" class="inline-alert modal-inline-alert" role="alert">
            <span>{{ displayError }}</span>
          </div>

          <form class="auth-code-form" @submit.prevent="handleVerify">
            <div class="field-group">
              <label for="auth-challenge-code" class="field-label">动态验证码</label>
              <div class="auth-code-row">
                <input
                  id="auth-challenge-code"
                  ref="codeInputRef"
                  type="text"
                  inputmode="numeric"
                  autocomplete="one-time-code"
                  maxlength="12"
                  placeholder="请输入 6 位动态码"
                  class="text-input auth-code-input"
                  :value="code"
                  :disabled="isVerifying || isCancelling"
                  @input="handleCodeInput"
                >
                <button
                  type="button"
                  class="btn-subtle"
                  :disabled="isBusy || accounts.retryCountdown > 0"
                  @click="accounts.sendChallengeCode()"
                >
                  {{ sendButtonLabel }}
                </button>
              </div>
              <p class="field-hint">
                点击“发送短信动态码”后将通过学校统一认证接口发送至绑定手机，随后输入 6 位数字并提交。
              </p>
            </div>

            <footer class="modal-actions modal-actions-split">
              <div class="action-btns">
                <button
                  type="button"
                  class="btn-danger-outline"
                  :disabled="isBusy"
                  @click="accounts.cancelChallenge()"
                >
                  {{ isCancelling ? '取消中…' : '取消登录验证' }}
                </button>
                <button
                  type="button"
                  class="btn-ghost"
                  :disabled="isBusy"
                  title="暂时收起弹窗，稍后可在顶部栏或账户中心重新打开"
                  @click="accounts.dismissChallengeModal()"
                >
                  暂隐藏
                </button>
              </div>

              <button
                type="submit"
                class="primary"
                :disabled="!canVerify"
              >
                {{ isVerifying ? '正在校验…' : '提交验证' }}
              </button>
            </footer>
          </form>
        </div>
      </div>
    </div>
  </Teleport>
</template>
