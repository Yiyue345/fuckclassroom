import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch } from 'vue'
import { errorText } from '../bridge'
import type {
  AccountsSnapshot,
  AuthChallenge,
  AuthChallengeResponse,
  CredentialsMutationResponse,
} from '../bridge'
import { useRuntimeStore } from './runtime'
import { useTasksStore } from './tasks'

const ACTIVE_POLL_MS = 1200
const BUSY_POLL_MS = 2200
const IDLE_POLL_MS = 4500

export const useAccountsStore = defineStore('accounts', () => {
  const runtime = useRuntimeStore()
  const tasksStore = useTasksStore()

  const snapshot = shallowRef<AccountsSnapshot | null>(null)
  const loading = ref(false)
  const loadError = ref('')
  const savingCredentials = ref(false)
  const clearingCredentials = ref(false)

  const activeChallenge = shallowRef<AuthChallenge | null>(null)
  const challengeBusy = ref<'send' | 'verify' | 'cancel' | ''>('')
  const challengeActionError = ref('')
  const dismissedChallengeId = ref<string | null>(null)
  const retryCountdown = ref(0)

  let pollTimer: number | undefined
  let countdownTimer: number | undefined
  let pollingInFlight = false

  const hasActiveChallenge = computed(() => activeChallenge.value !== null)
  const shouldShowChallengeModal = computed(
    () =>
      activeChallenge.value !== null &&
      dismissedChallengeId.value !== activeChallenge.value.id,
  )

  function syncChallenge(next: AuthChallenge | null) {
    const prev = activeChallenge.value
    activeChallenge.value = next

    if (next) {
      retryCountdown.value = Math.max(0, next.retry_after || 0)
      if (!prev || prev.id !== next.id) {
        dismissedChallengeId.value = null
        challengeActionError.value = ''
      }
      if (next.error) {
        challengeActionError.value = ''
      }
    } else {
      retryCountdown.value = 0
      dismissedChallengeId.value = null
      challengeActionError.value = ''
      if (prev) {
        // Challenge resolved or expired — refresh accounts snapshot so sessions reflect new state.
        void fetchAccounts()
      }
    }
  }

  async function fetchAccounts() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loading.value = true
    loadError.value = ''
    try {
      const data = await runtime.request<AccountsSnapshot>('/api/v1/accounts')
      snapshot.value = data
      syncChallenge(data.active_challenge ?? null)
    } catch (error) {
      loadError.value = errorText(error)
    } finally {
      loading.value = false
    }
  }

  async function pollChallenge() {
    if (!runtime.ready || !runtime.isDesktopBackend || pollingInFlight) return
    pollingInFlight = true
    try {
      const data = await runtime.request<AuthChallengeResponse>('/api/v1/auth/challenge')
      syncChallenge(data.challenge ?? null)
    } catch {
      // Quietly ignore transient polling failures while sidecar reloads.
    } finally {
      pollingInFlight = false
    }
  }

  function scheduleNextPoll() {
    window.clearTimeout(pollTimer)
    if (!runtime.ready || !runtime.isDesktopBackend) return
    const delay = activeChallenge.value
      ? ACTIVE_POLL_MS
      : tasksStore.runningCount > 0
        ? BUSY_POLL_MS
        : IDLE_POLL_MS
    pollTimer = window.setTimeout(async () => {
      await pollChallenge()
      scheduleNextPoll()
    }, delay)
  }

  function startCountdownLoop() {
    if (countdownTimer !== undefined) return
    countdownTimer = window.setInterval(() => {
      if (retryCountdown.value > 0) {
        retryCountdown.value -= 1
      }
    }, 1000)
  }

  async function saveCredentials(username: string, password: string): Promise<boolean> {
    savingCredentials.value = true
    try {
      const res = await runtime.request<CredentialsMutationResponse>('/api/v1/accounts/credentials', {
        method: 'PUT',
        body: JSON.stringify({ username: username.trim(), password }),
      })
      if (snapshot.value) {
        snapshot.value = {
          ...snapshot.value,
          has_credentials: res.has_credentials,
          can_clear_credentials: res.can_clear_credentials,
          username: res.username,
          credential_status: res.credential_status,
        }
      }
      runtime.pushToast('统一桂电账号凭据已安全保存', 'success')
      await fetchAccounts()
      return true
    } catch (error) {
      runtime.pushToast(`保存账号凭据失败：${errorText(error)}`, 'error')
      return false
    } finally {
      savingCredentials.value = false
    }
  }

  async function clearCredentials(): Promise<boolean> {
    clearingCredentials.value = true
    try {
      const res = await runtime.request<CredentialsMutationResponse>('/api/v1/accounts/credentials', {
        method: 'DELETE',
      })
      if (snapshot.value) {
        snapshot.value = {
          ...snapshot.value,
          has_credentials: res.has_credentials,
          can_clear_credentials: res.can_clear_credentials,
          username: res.username,
          credential_status: res.credential_status,
        }
      }
      runtime.pushToast('已清除保存的账号凭据与 WebVPN 会话', 'info')
      await fetchAccounts()
      return true
    } catch (error) {
      runtime.pushToast(`清除凭据失败：${errorText(error)}`, 'error')
      return false
    } finally {
      clearingCredentials.value = false
    }
  }

  async function sendChallengeCode() {
    const challenge = activeChallenge.value
    if (!challenge) return
    challengeBusy.value = 'send'
    challengeActionError.value = ''
    try {
      await runtime.request<{ ok: boolean }>(
        `/api/v1/auth/challenge/${encodeURIComponent(challenge.id)}/send`,
        { method: 'POST' },
      )
      await pollChallenge()
      scheduleNextPoll()
    } catch (error) {
      challengeActionError.value = errorText(error)
    } finally {
      challengeBusy.value = ''
    }
  }

  async function verifyChallengeCode(code: string): Promise<boolean> {
    const challenge = activeChallenge.value
    if (!challenge) return false
    challengeBusy.value = 'verify'
    challengeActionError.value = ''
    try {
      await runtime.request<{ ok: boolean }>(
        `/api/v1/auth/challenge/${encodeURIComponent(challenge.id)}/verify`,
        {
          method: 'POST',
          body: JSON.stringify({ code: code.trim() }),
        },
      )
      await pollChallenge()
      scheduleNextPoll()
      return true
    } catch (error) {
      challengeActionError.value = errorText(error)
      return false
    } finally {
      challengeBusy.value = ''
    }
  }

  async function cancelChallenge() {
    const challenge = activeChallenge.value
    if (!challenge) return
    challengeBusy.value = 'cancel'
    challengeActionError.value = ''
    try {
      await runtime.request<{ ok: boolean }>(
        `/api/v1/auth/challenge/${encodeURIComponent(challenge.id)}/cancel`,
        { method: 'POST' },
      )
      runtime.pushToast('已取消登录二次验证', 'warning')
      await pollChallenge()
      scheduleNextPoll()
    } catch (error) {
      challengeActionError.value = errorText(error)
    } finally {
      challengeBusy.value = ''
    }
  }

  function dismissChallengeModal() {
    if (activeChallenge.value) {
      dismissedChallengeId.value = activeChallenge.value.id
    }
  }

  function reopenChallengeModal() {
    dismissedChallengeId.value = null
  }

  function bind() {
    startCountdownLoop()
    watch(
      () => [runtime.ready, runtime.isDesktopBackend] as const,
      ([isReady, isDesktop]) => {
        window.clearTimeout(pollTimer)
        if (isReady && isDesktop) {
          void pollChallenge().finally(() => scheduleNextPoll())
        } else {
          snapshot.value = null
          activeChallenge.value = null
          retryCountdown.value = 0
        }
      },
      { immediate: true },
    )
    watch(
      () => tasksStore.runningCount,
      (running, prev) => {
        if (running > prev && runtime.ready && runtime.isDesktopBackend) {
          scheduleNextPoll()
        }
      },
    )
  }

  bind()

  return {
    snapshot,
    loading,
    loadError,
    savingCredentials,
    clearingCredentials,
    activeChallenge,
    hasActiveChallenge,
    shouldShowChallengeModal,
    challengeBusy,
    challengeActionError,
    retryCountdown,
    fetchAccounts,
    pollChallenge,
    saveCredentials,
    clearCredentials,
    sendChallengeCode,
    verifyChallengeCode,
    cancelChallenge,
    dismissChallengeModal,
    reopenChallengeModal,
  }
})
