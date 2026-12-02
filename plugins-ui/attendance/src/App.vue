<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcModal,
  FcStatCard,
  FcTabs,
  type FcBannerTone,
  type FcTabItem,
  type FcTone,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import {
  connectAttendanceBridge,
  extractErrorMessage,
  fetchAttendanceStatus,
  fetchQrStatus,
  fetchSmsCaptchaBlobUrl,
  loginKetangpaiPassword,
  logoutKetangpaiSession,
  sendKetangpaiSms,
  startKetangpaiSms,
  triggerSlideQrScan,
  verifyKetangpaiSession,
  verifyKetangpaiSms,
} from './api'
import type { KetangpaiSessionStatus, QrScanResponse, QrScannerStatus } from './types'

const clientRef = ref<PluginUiClient | null>(null)
const standalone = ref(false)
const standaloneReason = ref('')
const theme = ref<Theme>('light')
const initializing = ref(true)

const session = ref<KetangpaiSessionStatus>({
  account: '',
  is_saved: false,
  is_valid: null,
  login_method: '',
  checked_at: null,
  message: '等待连接课堂派会话状态',
})

const qrStatus = ref<QrScannerStatus>({
  available: false,
  engine: null,
  initialized: false,
  message: '尚未检测二维码识别引擎',
})

const notice = ref<{ tone: FcBannerTone; title: string; text: string } | null>(null)
const refreshingStatus = ref(false)
const verifyingSession = ref(false)
const loggingOut = ref(false)
const logoutModalOpen = ref(false)

// Dual Login Tabs
const loginTab = ref('password')
const loginTabs: FcTabItem[] = [
  { id: 'password', label: '密码登录' },
  { id: 'sms', label: '短信验证码登录' },
]

// Password Login
const passwordAccount = ref('')
const passwordSecret = ref('')
const passwordSubmitting = ref(false)

// SMS Guided Login
const smsStep = ref<1 | 2 | 3>(1)
const smsMobile = ref('')
const smsSessionId = ref('')
const smsCaptchaBlobUrl = ref('')
const smsCaptchaCode = ref('')
const smsVerifyCode = ref('')
const smsBusy = ref(false)
const smsCaptchaLoading = ref(false)
const smsHint = ref('')

// Manual QR Slide Scan Diagnostics
const qrRefreshing = ref(false)
const scanCourseId = ref('')
const scanLessonId = ref('')
const scanSlideId = ref('')
const scanningQr = ref(false)
const scanResult = ref<QrScanResponse | null>(null)
const scanError = ref('')

let disposeBridge = () => {}

function revokeCaptchaBlob(): void {
  if (smsCaptchaBlobUrl.value) {
    URL.revokeObjectURL(smsCaptchaBlobUrl.value)
    smsCaptchaBlobUrl.value = ''
  }
}

function setNotice(tone: FcBannerTone, title: string, text: string): void {
  notice.value = { tone, title, text }
}

function togglePreviewTheme(): void {
  const next: Theme = theme.value === 'dark' ? 'light' : 'dark'
  theme.value = next
  document.documentElement.dataset.theme = next
}

const sessionTone = computed<FcTone>(() => {
  if (session.value.is_valid === true) return 'success'
  if (session.value.is_valid === false) return 'danger'
  if (session.value.is_saved) return 'warning'
  return 'neutral'
})

const sessionBadgeLabel = computed(() => {
  if (session.value.is_valid === true) return '会话有效'
  if (session.value.is_valid === false) return '会话失效'
  if (session.value.is_saved) return '已保存（待验证）'
  return '未登录'
})

const loginMethodLabel = computed(() => {
  if (session.value.login_method === 'password') return '密码登录'
  if (session.value.login_method === 'sms') return '短信验证码登录'
  return '未记录'
})

const qrTone = computed<FcTone>(() => {
  if (qrStatus.value.available && qrStatus.value.initialized) return 'success'
  if (qrStatus.value.available) return 'primary'
  return 'danger'
})

const qrBadgeLabel = computed(() => {
  if (!qrStatus.value.available) return '不可用'
  return qrStatus.value.initialized ? '已就绪' : '可用（懒加载）'
})

function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function platformLabel(platform: string): string {
  if (platform === 'changke') return '畅课'
  if (platform === 'ketangpai') return '课堂派'
  if (platform === 'web') return '网页链接'
  return '其他二维码'
}

function signTone(success: boolean, state: string): FcTone {
  if (success) return 'success'
  if (state === 'login_required' || state === 'official_required' || state === 'expired') {
    return 'warning'
  }
  return 'danger'
}

async function refreshAllStatus(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  refreshingStatus.value = true
  try {
    const data = await fetchAttendanceStatus(client)
    session.value = data.ketangpai
    qrStatus.value = data.qr
  } catch (error) {
    setNotice('danger', '读取状态失败', extractErrorMessage(error, '无法获取签到与课堂派状态'))
  } finally {
    refreshingStatus.value = false
  }
}

async function refreshQrOnly(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  qrRefreshing.value = true
  try {
    qrStatus.value = await fetchQrStatus(client)
  } catch (error) {
    setNotice('danger', '刷新识别引擎状态失败', extractErrorMessage(error))
  } finally {
    qrRefreshing.value = false
  }
}

async function handleVerifySession(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  verifyingSession.value = true
  try {
    const res = await verifyKetangpaiSession(client)
    session.value = res.status
    setNotice(
      res.status.is_valid ? 'success' : 'warning',
      res.status.is_valid ? '会话验证通过' : '会话需要重新登录',
      res.status.message || '已完成课堂派会话有效性检查',
    )
  } catch (error) {
    setNotice('danger', '验证课堂派会话失败', extractErrorMessage(error))
  } finally {
    verifyingSession.value = false
  }
}

async function confirmLogout(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  loggingOut.value = true
  try {
    const res = await logoutKetangpaiSession(client)
    session.value = res.status
    logoutModalOpen.value = false
    setNotice('info', '已退出课堂派', res.status.message || '已清除本地保存的课堂派会话')
  } catch (error) {
    setNotice('danger', '退出登录失败', extractErrorMessage(error))
  } finally {
    loggingOut.value = false
  }
}

async function handlePasswordLogin(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  const account = passwordAccount.value.trim()
  const password = passwordSecret.value
  // Clear password field immediately upon submission for credential hygiene.
  passwordSecret.value = ''

  if (!account || !password) {
    setNotice('warning', '请填写完整登录信息', '请输入课堂派账号和密码。')
    return
  }

  passwordSubmitting.value = true
  try {
    const res = await loginKetangpaiPassword(client, account, password)
    session.value = res.status
    setNotice(
      'success',
      '课堂派密码登录成功',
      res.status.message || `已保存账号 ${res.status.account || '***'} 的会话`,
    )
  } catch (error) {
    setNotice('danger', '密码登录失败', extractErrorMessage(error))
  } finally {
    passwordSubmitting.value = false
  }
}

async function loadCaptchaForCurrentSession(): Promise<void> {
  const client = clientRef.value
  if (!client || !smsSessionId.value) return
  smsCaptchaLoading.value = true
  try {
    const nextUrl = await fetchSmsCaptchaBlobUrl(client, smsSessionId.value)
    revokeCaptchaBlob()
    smsCaptchaBlobUrl.value = nextUrl
  } catch (error) {
    setNotice('danger', '加载图形验证码失败', extractErrorMessage(error))
  } finally {
    smsCaptchaLoading.value = false
  }
}

async function handleSmsStart(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  const mobile = smsMobile.value.trim()
  if (!/^1\d{10}$/.test(mobile)) {
    setNotice('warning', '手机号格式不正确', '请输入有效的 11 位中国大陆手机号。')
    return
  }
  smsBusy.value = true
  smsHint.value = ''
  try {
    const res = await startKetangpaiSms(client, mobile)
    smsSessionId.value = res.session_id
    smsCaptchaCode.value = ''
    smsVerifyCode.value = ''
    await loadCaptchaForCurrentSession()
    smsStep.value = 2
    smsHint.value = '请输入下方图形验证码，然后发送短信验证码。'
  } catch (error) {
    setNotice('danger', '启动短信登录失败', extractErrorMessage(error))
  } finally {
    smsBusy.value = false
  }
}

async function handleSmsSend(): Promise<void> {
  const client = clientRef.value
  if (!client || !smsSessionId.value) return
  const captcha = smsCaptchaCode.value.trim()
  if (!captcha) {
    setNotice('warning', '请输入图形验证码', '请先填写图片中显示的字符。')
    return
  }
  smsBusy.value = true
  try {
    const res = await sendKetangpaiSms(client, smsSessionId.value, captcha)
    smsStep.value = 3
    smsHint.value = res.message || '短信验证码已发送，请查收并输入。'
    setNotice('success', '短信验证码已发送', smsHint.value)
  } catch (error) {
    setNotice('danger', '发送短信验证码失败', extractErrorMessage(error))
    await loadCaptchaForCurrentSession()
    smsCaptchaCode.value = ''
  } finally {
    smsBusy.value = false
  }
}

async function handleSmsVerify(): Promise<void> {
  const client = clientRef.value
  if (!client || !smsSessionId.value) return
  const code = smsVerifyCode.value.trim()
  if (!code) {
    setNotice('warning', '请输入短信验证码', '请填写手机收到的短信验证码。')
    return
  }
  smsBusy.value = true
  try {
    const res = await verifyKetangpaiSms(client, smsSessionId.value, code)
    session.value = res.status
    resetSmsFlow()
    setNotice('success', '课堂派短信登录成功', res.status.message || '会话已更新并保存')
  } catch (error) {
    setNotice('danger', '短信验证码校验失败', extractErrorMessage(error))
  } finally {
    smsBusy.value = false
  }
}

function resetSmsFlow(): void {
  revokeCaptchaBlob()
  smsSessionId.value = ''
  smsCaptchaCode.value = ''
  smsVerifyCode.value = ''
  smsHint.value = ''
  smsStep.value = 1
}

async function handleManualQrScan(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  const courseId = scanCourseId.value.trim()
  const lessonId = scanLessonId.value.trim()
  const slideId = Number(scanSlideId.value.trim())

  if (!courseId || !lessonId || !Number.isInteger(slideId) || slideId <= 0) {
    scanError.value = '请填写有效的课程编号、课堂编号和正整数 PPT 页编号。'
    return
  }

  scanningQr.value = true
  scanError.value = ''
  try {
    scanResult.value = await triggerSlideQrScan(client, courseId, lessonId, slideId)
  } catch (error) {
    scanResult.value = null
    scanError.value = extractErrorMessage(error, '识别直播课件二维码失败')
  } finally {
    scanningQr.value = false
  }
}

onMounted(async () => {
  const { connection, dispose } = await connectAttendanceBridge((config) => {
    theme.value = config.theme
  })
  disposeBridge = dispose
  clientRef.value = connection.client
  standalone.value = connection.standalone
  standaloneReason.value = connection.reason ?? ''
  theme.value = connection.theme
  document.documentElement.dataset.theme = connection.theme
  initializing.value = false

  if (connection.client) {
    await refreshAllStatus()
  }
})

onBeforeUnmount(() => {
  revokeCaptchaBlob()
  disposeBridge()
})
</script>

<template>
  <main class="page-shell">
    <header class="page-header">
      <div class="page-title-group">
        <h1 class="page-title">签到与课堂派</h1>
        <p class="page-subtitle">
          管理课堂派本地登录会话，并检查直播课件二维码识别与自动签到引擎状态
        </p>
      </div>
      <div class="header-actions">
        <FcButton v-if="standalone" variant="ghost" size="sm" @click="togglePreviewTheme">
          切换{{ theme === 'dark' ? '浅色' : '深色' }}主题
        </FcButton>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="refreshingStatus"
          :disabled="standalone || initializing"
          @click="refreshAllStatus"
        >
          刷新全部状态
        </FcButton>
      </div>
    </header>

    <FcBanner v-if="standalone" tone="warning" title="独立预览模式">
      {{ standaloneReason }}
    </FcBanner>

    <FcBanner
      v-if="notice"
      :tone="notice.tone"
      :title="notice.title"
      dismissible
      @dismiss="notice = null"
    >
      {{ notice.text }}
    </FcBanner>

    <!-- Top Session & Scanner Summary -->
    <FcCard title="课堂派会话状态" subtitle="仅展示脱敏账号与会话状态，凭据由本机安全保存">
      <template #actions>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="verifyingSession"
          :disabled="standalone || !session.is_saved"
          @click="handleVerifySession"
        >
          验证会话
        </FcButton>
        <FcButton
          variant="danger"
          size="sm"
          :disabled="standalone || !session.is_saved"
          @click="logoutModalOpen = true"
        >
          退出登录
        </FcButton>
      </template>

      <div class="session-strip">
        <div class="session-meta">
          <div class="session-row">
            <span class="session-account mono">{{ session.account || '未绑定课堂派账号' }}</span>
            <FcBadge :tone="sessionTone" dot>
              {{ sessionBadgeLabel }}
            </FcBadge>
            <FcBadge v-if="session.login_method" tone="primary" size="sm">
              {{ loginMethodLabel }}
            </FcBadge>
          </div>
          <div class="session-details">
            <span>状态说明：{{ session.message || '暂无记录' }}</span>
            <span>最近检查：{{ formatTime(session.checked_at) }}</span>
          </div>
        </div>
      </div>
    </FcCard>

    <section class="stats-grid" aria-label="关键状态概览">
      <FcStatCard
        label="课堂派会话"
        :value="sessionBadgeLabel"
        :hint="session.account ? `账号 ${session.account}` : '尚未保存本地会话'"
        :tone="sessionTone"
      />
      <FcStatCard
        label="登录方式"
        :value="loginMethodLabel"
        :hint="session.checked_at ? `校验于 ${formatTime(session.checked_at)}` : '登录后可点击验证会话'"
        tone="primary"
      />
      <FcStatCard
        label="二维码识别引擎"
        :value="qrStatus.engine ? qrStatus.engine.toUpperCase() : '未安装'"
        :hint="qrStatus.message"
        :tone="qrTone"
      />
    </section>

    <!-- Main 2-Column Workspace -->
    <div class="workspace-grid">
      <!-- Dual Login Panel -->
      <FcCard
        title="课堂派账号登录"
        subtitle="支持账号密码直接登录，或通过手机号 + 图形验证码 + 短信验证码分步登录"
      >
        <FcTabs v-model="loginTab" :items="loginTabs" variant="segmented" aria-label="课堂派登录方式" />

        <!-- Password Login Tab -->
        <form
          v-if="loginTab === 'password'"
          class="form-stack"
          autocomplete="off"
          @submit.prevent="handlePasswordLogin"
        >
          <div class="field">
            <label class="field-label" for="ktp-account">课堂派账号（手机号或邮箱）</label>
            <input
              id="ktp-account"
              v-model="passwordAccount"
              class="fc-input"
              type="text"
              placeholder="请输入课堂派手机号或邮箱"
              :disabled="standalone || passwordSubmitting"
              required
            />
          </div>

          <div class="field">
            <label class="field-label" for="ktp-password">密码</label>
            <input
              id="ktp-password"
              v-model="passwordSecret"
              class="fc-input"
              type="password"
              placeholder="提交后将立即清空输入框"
              :disabled="standalone || passwordSubmitting"
              required
            />
            <span class="field-hint">安全提示：提交请求后前端会立即清空密码字段，且不在日志或状态中回显。</span>
          </div>

          <div class="actions-row">
            <FcButton
              type="submit"
              variant="primary"
              :loading="passwordSubmitting"
              :disabled="standalone"
            >
              登录课堂派
            </FcButton>
          </div>
        </form>

        <!-- SMS Guided Login Tab -->
        <div v-else class="form-stack">
          <div class="stepper" role="list" aria-label="短信登录步骤">
            <div
              class="step-pill"
              :class="{
                'step-pill--active': smsStep === 1,
                'step-pill--done': smsStep > 1,
              }"
              role="listitem"
            >
              <span class="step-index">1</span>
              <span>输入手机号</span>
            </div>
            <div
              class="step-pill"
              :class="{
                'step-pill--active': smsStep === 2,
                'step-pill--done': smsStep > 2,
              }"
              role="listitem"
            >
              <span class="step-index">2</span>
              <span>图形验证码</span>
            </div>
            <div
              class="step-pill"
              :class="{ 'step-pill--active': smsStep === 3 }"
              role="listitem"
            >
              <span class="step-index">3</span>
              <span>短信验证登录</span>
            </div>
          </div>

          <FcBanner v-if="smsHint" tone="info">
            {{ smsHint }}
          </FcBanner>

          <!-- Step 1 -->
          <form v-if="smsStep === 1" class="form-stack" @submit.prevent="handleSmsStart">
            <div class="field">
              <label class="field-label" for="sms-mobile">手机号码</label>
              <input
                id="sms-mobile"
                v-model="smsMobile"
                class="fc-input mono"
                type="tel"
                inputmode="numeric"
                maxlength="11"
                placeholder="请输入 11 位手机号（1xxxxxxxxxx）"
                :disabled="standalone || smsBusy"
                required
              />
            </div>
            <div class="actions-row">
              <FcButton type="submit" variant="primary" :loading="smsBusy" :disabled="standalone">
                获取图形验证码
              </FcButton>
            </div>
          </form>

          <!-- Step 2 -->
          <form v-else-if="smsStep === 2" class="form-stack" @submit.prevent="handleSmsSend">
            <div class="field">
              <span class="field-label">图形验证码（通过 Bearer 令牌安全拉取）</span>
              <div class="captcha-box">
                <img
                  v-if="smsCaptchaBlobUrl"
                  :src="smsCaptchaBlobUrl"
                  alt="课堂派图形验证码"
                  class="captcha-img"
                />
                <div v-else class="captcha-placeholder">
                  {{ smsCaptchaLoading ? '正在加载验证码…' : '暂无图片' }}
                </div>
                <FcButton
                  variant="secondary"
                  size="sm"
                  :loading="smsCaptchaLoading"
                  :disabled="standalone || smsBusy"
                  @click="loadCaptchaForCurrentSession"
                >
                  换一张
                </FcButton>
              </div>
            </div>

            <div class="field">
              <label class="field-label" for="sms-captcha">输入图形验证码</label>
              <input
                id="sms-captcha"
                v-model="smsCaptchaCode"
                class="fc-input mono"
                type="text"
                placeholder="请输入上方图片中的字符"
                :disabled="standalone || smsBusy"
                required
              />
            </div>

            <div class="actions-row">
              <FcButton type="submit" variant="primary" :loading="smsBusy" :disabled="standalone">
                发送短信验证码
              </FcButton>
              <FcButton variant="ghost" :disabled="smsBusy" @click="resetSmsFlow">
                重新输入手机号
              </FcButton>
            </div>
          </form>

          <!-- Step 3 -->
          <form v-else class="form-stack" @submit.prevent="handleSmsVerify">
            <div class="field">
              <label class="field-label" for="sms-code">短信验证码</label>
              <input
                id="sms-code"
                v-model="smsVerifyCode"
                class="fc-input mono"
                type="text"
                inputmode="numeric"
                placeholder="请输入手机收到的 4～6 位验证码"
                :disabled="standalone || smsBusy"
                required
              />
              <span class="field-hint">手机号：{{ smsMobile }}</span>
            </div>

            <div class="actions-row">
              <FcButton type="submit" variant="primary" :loading="smsBusy" :disabled="standalone">
                验证并登录
              </FcButton>
              <FcButton
                variant="secondary"
                :disabled="smsBusy"
                @click="smsStep = 2; loadCaptchaForCurrentSession()"
              >
                返回重发短信
              </FcButton>
              <FcButton variant="ghost" :disabled="smsBusy" @click="resetSmsFlow">
                重新开始
              </FcButton>
            </div>
          </form>
        </div>
      </FcCard>

      <!-- Live QR Scanner Diagnostics -->
      <FcCard title="直播课件二维码诊断" subtitle="检查本地二维码识别后端状态，并支持手动触发单页课件扫描">
        <template #actions>
          <FcButton
            variant="ghost"
            size="sm"
            :loading="qrRefreshing"
            :disabled="standalone"
            @click="refreshQrOnly"
          >
            检测引擎
          </FcButton>
        </template>

        <div class="diag-kv">
          <div class="diag-item">
            <span class="diag-label">引擎可用性</span>
            <span class="diag-value">
              <FcBadge :tone="qrTone" size="sm" dot>{{ qrBadgeLabel }}</FcBadge>
            </span>
          </div>
          <div class="diag-item">
            <span class="diag-label">当前引擎</span>
            <span class="diag-value mono">{{ qrStatus.engine || '无可用引擎' }}</span>
          </div>
          <div class="diag-item">
            <span class="diag-label">初始化状态</span>
            <span class="diag-value">{{ qrStatus.initialized ? '已初始化' : '首次扫描时加载' }}</span>
          </div>
          <div class="diag-item">
            <span class="diag-label">诊断说明</span>
            <span class="diag-value">{{ qrStatus.message }}</span>
          </div>
        </div>

        <hr class="section-divider" />

        <h4 class="section-heading">手动扫描直播 PPT 二维码</h4>
        <p class="muted" style="margin: 0 0 10px">
          输入正在直播课程的编号与 PPT 页 ID，可立即识别该页二维码并尝试自动签到（畅课 / 课堂派）。
        </p>

        <form class="form-stack" style="margin-top: 8px" @submit.prevent="handleManualQrScan">
          <div class="field-row">
            <div class="field">
              <label class="field-label" for="qr-course-id">课程 ID</label>
              <input
                id="qr-course-id"
                v-model="scanCourseId"
                class="fc-input mono"
                type="text"
                placeholder="例如 12345"
                :disabled="standalone || scanningQr"
              />
            </div>
            <div class="field">
              <label class="field-label" for="qr-lesson-id">课堂 ID</label>
              <input
                id="qr-lesson-id"
                v-model="scanLessonId"
                class="fc-input mono"
                type="text"
                placeholder="例如 67890"
                :disabled="standalone || scanningQr"
              />
            </div>
            <div class="field">
              <label class="field-label" for="qr-slide-id">PPT 页 ID</label>
              <input
                id="qr-slide-id"
                v-model="scanSlideId"
                class="fc-input mono"
                type="number"
                min="1"
                step="1"
                placeholder="正整数"
                :disabled="standalone || scanningQr"
              />
            </div>
          </div>

          <div class="actions-row">
            <FcButton
              type="submit"
              variant="primary"
              size="sm"
              :loading="scanningQr"
              :disabled="standalone || !qrStatus.available"
            >
              立即识别并签到
            </FcButton>
          </div>
        </form>

        <FcBanner
          v-if="scanError"
          tone="danger"
          title="识别失败"
          style="margin-top: 12px"
          dismissible
          @dismiss="scanError = ''"
        >
          {{ scanError }}
        </FcBanner>

        <div v-if="scanResult" class="scan-result-card">
          <div class="scan-match-head">
            <strong style="font-size: 13px">
              第 <span class="mono">{{ scanResult.slide_id }}</span> 页扫描结果
            </strong>
            <FcBadge :tone="scanResult.count > 0 ? 'primary' : 'neutral'" size="sm">
              识别到 {{ scanResult.count }} 个二维码
            </FcBadge>
          </div>
          <div v-if="scanResult.created_at" class="muted">
            课件时间：{{ formatTime(scanResult.created_at) }}
          </div>

          <FcEmptyState
            v-if="scanResult.matches.length === 0"
            title="未检测到二维码"
            description="该页直播 PPT 图片中未发现可解析的签到二维码。"
            compact
          />

          <div v-else class="scan-match-list">
            <div
              v-for="(match, idx) in scanResult.matches"
              :key="idx"
              class="scan-match-item"
            >
              <div class="scan-match-head">
                <FcBadge tone="primary" size="sm">{{ platformLabel(match.platform) }}</FcBadge>
                <FcBadge
                  v-if="match.sign"
                  :tone="signTone(match.sign.success, match.sign.state)"
                  size="sm"
                  dot
                >
                  {{ match.sign.success ? '签到成功' : match.sign.state }}
                </FcBadge>
                <FcBadge v-else tone="neutral" size="sm">非自动签到码</FcBadge>
              </div>
              <div v-if="match.sign" style="font-size: 13px">
                {{ match.sign.message }}
              </div>
              <div v-if="match.sign && match.sign.retryable" class="muted">
                此错误可稍后重试。
              </div>
            </div>
          </div>
        </div>
      </FcCard>
    </div>

    <!-- Logout Confirm Modal -->
    <FcModal
      v-model:open="logoutModalOpen"
      title="确认退出课堂派登录"
      subtitle="退出后将清除本机保存的课堂派会话，后续课堂派二维码自动签到需要重新登录。"
      :width="440"
    >
      <p style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定要退出当前账号 <strong class="mono">{{ session.account || '—' }}</strong> 吗？
      </p>
      <template #footer>
        <FcButton variant="ghost" :disabled="loggingOut" @click="logoutModalOpen = false">
          取消
        </FcButton>
        <FcButton variant="danger" :loading="loggingOut" @click="confirmLogout">
          确认退出
        </FcButton>
      </template>
    </FcModal>
  </main>
</template>
