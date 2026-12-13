<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { PluginSessionStatus, WebVpnState } from '../bridge'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { usePluginHostStore } from '../stores/pluginHost'
import { useAccountsStore } from '../stores/accounts'
import { useRuntimeStore } from '../stores/runtime'

const runtime = useRuntimeStore()
const accounts = useAccountsStore()
const pluginHost = usePluginHostStore()

const usernameInput = ref('')
const passwordInput = ref('')
const showPassword = ref(false)
const confirmClearOpen = ref(false)
const formError = ref('')

const clearingSessions = ref(false)
async function clearSessions() {
  if (clearingSessions.value || !window.confirm('清除所有插件登录状态？已保存的自动登录凭据会保留。')) return
  clearingSessions.value = true
  try {
    await runtime.request('/api/v1/accounts/sessions/clear', {method:'POST',signal:AbortSignal.timeout(30000)})
    runtime.pushToast('已清除插件登录状态', 'success')
  } catch (error) { runtime.pushToast(String(error), 'error') }
  finally { clearingSessions.value = false; await accounts.fetchAccounts() }
}
const snapshot = computed(() => accounts.snapshot)

const canSubmitCredentials = computed(
  () =>
    !accounts.savingCredentials &&
    !accounts.clearingCredentials &&
    usernameInput.value.trim().length > 0 &&
    passwordInput.value.length > 0 &&
    runtime.ready,
)

function describeGateway(state: WebVpnState) {
  switch (state) {
    case 'authenticated':
      return { label: '已认证', tone: 'tone-green', pulse: false }
    case 'recovering':
      return { label: '会话恢复中', tone: 'tone-primary', pulse: true }
    case 'verification_required':
      return { label: '需要二次验证', tone: 'tone-amber', pulse: true }
    case 'expired':
      return { label: '会话已过期', tone: 'tone-amber', pulse: false }
    case 'login_required':
      return { label: '需要登录', tone: 'tone-amber', pulse: false }
    case 'unreachable':
      return { label: '网关不可达', tone: 'tone-red', pulse: false }
    case 'failed':
      return { label: '认证失败', tone: 'tone-red', pulse: false }
    case 'logged_out':
      return { label: '已退出', tone: 'tone-neutral', pulse: false }
    default:
      return { label: '待检测', tone: 'tone-neutral', pulse: false }
  }
}

const webvpnStatusMeta = computed(() => describeGateway(snapshot.value?.sessions.webvpn?.state ?? 'unknown'))

type SessionDisplayRow = {
  key: string
  title: string
  badgeLabel: string
  badgeTone: string
  message: string
  meta: string
}

const SESSION_LABELS: Record<string, string> = {
  classroom: '课堂回放平台',
  course_selection: '本科教务选课',
  selection: '本科教务选课',
  attendance: '课堂派 / 考勤',
  lab_selection: '实验教学选课',
}

function describePluginSession(key: string, status: PluginSessionStatus | null): SessionDisplayRow {
  const title = SESSION_LABELS[key] ?? key
  if (!status) {
    return {
      key,
      title,
      badgeLabel: '未启用或无会话',
      badgeTone: 'tone-neutral',
      message: '当前插件未提供活跃会话信息',
      meta: '',
    }
  }

  // WebVPN-shaped status (e.g. lab_selection)
  if (typeof status.state === 'string') {
    const gateway = describeGateway(status.state)
    return {
      key,
      title,
      badgeLabel: gateway.label,
      badgeTone: gateway.tone,
      message: status.reason || '共享 WebVPN 网关会话',
      meta: status.checked_at ? `检测于 ${status.checked_at}` : '',
    }
  }

  // Classroom-shaped status
  if (typeof status.is_logged_in === 'boolean') {
    return {
      key,
      title,
      badgeLabel: status.is_logged_in ? '已登录' : '未登录',
      badgeTone: status.is_logged_in ? 'tone-green' : 'tone-neutral',
      message: status.message || (status.is_logged_in ? '会话有效' : '尚未登录'),
      meta: status.saved_at ? `保存于 ${status.saved_at}` : '',
    }
  }

  // Selection / Attendance-shaped status
  const isValid = Boolean(status.is_valid)
  const isSaved = Boolean(status.is_saved)
  const badgeLabel = isValid ? '会话有效' : isSaved ? '已保存（待验证）' : '未登录'
  const badgeTone = isValid ? 'tone-green' : isSaved ? 'tone-amber' : 'tone-neutral'
  const metaParts: string[] = []
  if (status.account) metaParts.push(`账号：${status.account}`)
  if (status.login_method) metaParts.push(`方式：${status.login_method}`)
  if (status.checked_at) metaParts.push(`检查：${status.checked_at}`)
  else if (status.saved_at) metaParts.push(`保存：${status.saved_at}`)

  return {
    key: key === 'selection' ? 'course_selection' : key,
    title,
    badgeLabel,
    badgeTone,
    message: status.message || (isValid ? '会话可用' : '暂无有效会话'),
    meta: metaParts.join(' · '),
  }
}

const pluginSessionRows = computed<SessionDisplayRow[]>(() => {
  const sessions = snapshot.value?.sessions
  if (!sessions) return []
  const pluginEntries = Object.entries(sessions.plugins ?? {})
  if (pluginEntries.length > 0) {
    return pluginEntries.map(([key, value]) => describePluginSession(key, value))
  }
  const fallback: SessionDisplayRow[] = []
  if (sessions.classroom) {
    fallback.push(describePluginSession('classroom', sessions.classroom))
  }
  if (sessions.selection) {
    fallback.push(describePluginSession('selection', sessions.selection))
  }
  return fallback
})

async function handleSaveCredentials() {
  formError.value = ''
  const user = usernameInput.value.trim()
  const pass = passwordInput.value
  if (!user || !pass) {
    formError.value = '统一桂电学号/账号和密码均不能为空'
    return
  }
  const ok = await accounts.saveCredentials(user, pass)
  if (ok) {
    passwordInput.value = ''
    showPassword.value = false
  }
}

async function handleConfirmClear() {
  const ok = await accounts.clearCredentials()
  if (ok) {
    confirmClearOpen.value = false
    usernameInput.value = ''
    passwordInput.value = ''
  }
}

watch(
  () => snapshot.value?.username,
  (nextUser) => {
    if (typeof nextUser === 'string' && !usernameInput.value) {
      usernameInput.value = nextUser
    }
  },
  { immediate: true },
)

watch(
  () => runtime.ready,
  (ready) => {
    if (ready && runtime.isDesktopBackend && !snapshot.value && !accounts.loading) {
      void accounts.fetchAccounts()
    }
  },
)

onMounted(() => {
  if (runtime.ready && runtime.isDesktopBackend) {
    void accounts.fetchAccounts()
  }
})
</script>

<template>
  <div class="accounts-page">
    <!-- Active Auth Challenge Quick Trigger Banner -->
    <div v-if="accounts.activeChallenge" class="status-banner tone-amber" role="status">
      <div class="status-banner-copy">
        <span class="pulse-dot" />
        <div>
          <strong>有待处理的登录二次验证（{{ accounts.activeChallenge.system || '统一身份认证' }}）</strong>
          <p class="banner-sub">{{ accounts.activeChallenge.message || '请完成短信动态码验证以继续后台登录流程。' }}</p>
        </div>
      </div>
      <button type="button" class="primary btn-compact" @click="accounts.reopenChallengeModal()">
        打开验证弹窗
      </button>
    </div>

    <div v-if="accounts.loadError" class="inline-alert" role="alert">
      <span>加载账户状态失败：{{ accounts.loadError }}</span>
      <button type="button" class="btn-ghost" @click="accounts.fetchAccounts()">重试</button>
    </div>

    <div class="accounts-grid">
      <!-- Unified GUET Credentials Card -->
      <section class="card" aria-labelledby="guet-credentials-heading">
        <div class="card-head">
          <div>
            <h2 id="guet-credentials-heading">统一桂电账号凭据</h2>
            <p>供 WebVPN、教务选课、实验选课等可信插件共用的本地加密凭据。</p>
          </div>
          <span
            class="status-pill"
            :class="snapshot?.has_credentials ? 'tone-green' : 'tone-neutral'"
          >
            {{ snapshot?.has_credentials ? '已保存' : '未配置' }}
          </span>
        </div>

        <div class="credential-status-strip">
          <div class="credential-status-row">
            <span class="credential-meta-label">当前状态</span>
            <span class="credential-meta-value">
              {{ snapshot?.credential_status || (accounts.loading ? '正在读取凭据状态…' : '尚未保存统一桂电账号') }}
            </span>
          </div>
          <div v-if="snapshot?.username" class="credential-status-row">
            <span class="credential-meta-label">已绑定账号</span>
            <code class="credential-user-code">{{ snapshot.username }}</code>
          </div>
        </div>

        <form class="credentials-form" @submit.prevent="handleSaveCredentials">
          <div class="field-group">
            <label for="guet-username" class="field-label">学号 / 统一身份认证账号</label>
            <input
              id="guet-username"
              v-model="usernameInput"
              type="text"
              autocomplete="username"
              class="text-input"
              placeholder="例如 2200310101"
              :disabled="accounts.savingCredentials || accounts.clearingCredentials"
            >
          </div>

          <div class="field-group">
            <label for="guet-password" class="field-label">统一身份认证密码</label>
            <div class="input-with-action">
              <input
                id="guet-password"
                v-model="passwordInput"
                :type="showPassword ? 'text' : 'password'"
                autocomplete="current-password"
                class="text-input"
                :placeholder="snapshot?.has_credentials ? '输入新密码以更新保存的凭据' : '请输入密码'"
                :disabled="accounts.savingCredentials || accounts.clearingCredentials"
              >
              <button
                type="button"
                class="btn-subtle btn-compact"
                @click="showPassword = !showPassword"
              >
                {{ showPassword ? '隐藏' : '显示' }}
              </button>
            </div>
            <p class="field-hint">
              出于安全考虑，界面永不回显已保存的密码；保存或清除凭据将自动重置现有 WebVPN 网关会话。
            </p>
          </div>

          <p v-if="formError" class="field-error">{{ formError }}</p>

          <div class="credentials-actions">
            <button
              type="submit"
              class="primary"
              :disabled="!canSubmitCredentials"
            >
              {{ accounts.savingCredentials ? '保存中…' : (snapshot?.has_credentials ? '更新凭据' : '保存凭据') }}
            </button>
            <button
              v-if="snapshot?.can_clear_credentials"
              type="button"
              class="btn-danger-outline"
              :disabled="accounts.savingCredentials || accounts.clearingCredentials"
              @click="confirmClearOpen = true"
            >
              清除已保存凭据
            </button>
          </div>
        </form>
      </section>

      <!-- Right Column: WebVPN + Plugin Sessions -->
      <div class="accounts-right-stack">
        <section class="card" aria-labelledby="webvpn-heading">
          <div class="card-head">
            <div>
              <h2 id="webvpn-heading">WebVPN 网关会话</h2>
              <p>校外访问校园内网系统时由桌面后端自动维护的共享会话。</p>
            </div>
            <div class="action-btns">
              <span class="status-pill" :class="webvpnStatusMeta.tone">
                <span v-if="webvpnStatusMeta.pulse" class="pulse-dot" />
                {{ webvpnStatusMeta.label }}
              </span>
              <button
                type="button"
                class="btn-subtle btn-compact"
                :disabled="accounts.loading || !runtime.ready"
                @click="accounts.fetchAccounts()"
              >
                {{ accounts.loading ? '刷新中…' : '刷新' }}
              </button>
            </div>
          </div>

          <dl class="session-kv-list">
            <div class="session-kv">
              <dt>网关说明</dt>
              <dd>{{ snapshot?.sessions.webvpn?.reason || '暂无状态记录' }}</dd>
            </div>
            <div class="session-kv">
              <dt>最近检测</dt>
              <dd class="tabular-num">{{ snapshot?.sessions.webvpn?.checked_at || '尚未检测' }}</dd>
            </div>
            <div v-if="(snapshot?.sessions.webvpn?.retry_after ?? 0) > 0" class="session-kv">
              <dt>冷却剩余</dt>
              <dd class="tabular-num">{{ snapshot?.sessions.webvpn?.retry_after }} 秒</dd>
            </div>
          </dl>
        </section>

        <section class="card" aria-labelledby="plugin-sessions-heading">
          <div class="card-head">
            <div>
              <h2 id="plugin-sessions-heading">业务插件会话状态</h2>
              <p>各功能模块当前的登录态摘要（不暴露 Cookie 或认证票据）。</p>
            </div>
          </div>

          <button class="btn-danger-outline" :disabled="clearingSessions" @click="clearSessions">清除插件登录状态</button>
          <div v-if="accounts.loading && !snapshot" class="settings-empty-note">
            正在读取插件会话状态…
          </div>

          <div v-else-if="!pluginSessionRows.length" class="settings-empty-note">
            当前没有已注册会话面板的功能插件。
          </div>

          <ul v-else class="session-list">
            <li v-for="row in pluginSessionRows" :key="row.key" class="session-item">
              <div class="session-item-top">
                <strong>{{ row.title }}</strong>
                <RouterLink v-if="pluginHost.hasPage(row.key)" class="btn-subtle btn-compact"
                  :to="'/plugin/' + row.key">进入插件</RouterLink>
                <span class="status-pill" :class="row.badgeTone">{{ row.badgeLabel }}</span>
              </div>
              <p class="session-item-msg">{{ row.message }}</p>
              <span v-if="row.meta" class="session-item-meta">{{ row.meta }}</span>
            </li>
          </ul>
        </section>
      </div>
    </div>

    <ConfirmDialog
      :open="confirmClearOpen"
      title="确认清除统一桂电凭据"
      message="清除后将从本地删除已保存的账号密码，并同步清理当前 WebVPN 会话状态。"
      detail="如需再次自动登录教务、实验或 WebVPN 服务，届时需要重新填写账号与密码。"
      confirm-text="确认清除"
      cancel-text="保留凭据"
      tone="danger"
      :busy="accounts.clearingCredentials"
      @confirm="handleConfirmClear"
      @cancel="confirmClearOpen = false"
    />
  </div>
</template>
