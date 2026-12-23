<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { SettingsSaveResponse, TaskRecord } from '../bridge'
import { usePluginHostStore } from '../stores/pluginHost'
import { useSettingsStore } from '../stores/settings'
import { useTasksStore } from '../stores/tasks'
import { favorites, groups } from '../preferences'
import { useAccountsStore } from '../stores/accounts'
import { useRuntimeStore } from '../stores/runtime'
import NavIcon from './NavIcon.vue'

const props = defineProps<{ welcome: boolean }>()
const emit = defineEmits<{ finish: [] }>()
const runtime = useRuntimeStore()
const accounts = useAccountsStore()
const step = ref(0)
const user = ref('')
const password = ref('')
const failed = computed(() => runtime.bootstrap.phase === 'failed' || (runtime.connectionError && !runtime.ready && !runtime.syncing))
const selected = ref(groups.map(group => favorites.value.includes(group.ids[0])))
const plugins = usePluginHostStore()
const availableGroups = computed(() => groups.map((group, index) => {
  const ids = group.ids.filter(id => plugins.hasPage(id))
  const label = index === 1 && ids.length === 1
    ? (ids[0] === 'course_selection' ? '本科选课' : '实验课选课')
    : group.label
  return { index, ids, label }
}).filter(group => group.ids.length))
const settings = useSettingsStore()
const tasks = useTasksStore()
const themes = [
  { id: 'auto', label: '跟随系统' },
  { id: 'light', label: '浅色' },
  { id: 'dark', label: '深色' },
] as const
const theme = computed(() => runtime.followSystem ? 'auto' : runtime.theme)
const error = ref('')
const saving = ref(false)
const loginId = ref('')
const editing = ref(false)
const saved = computed(() => accounts.snapshot?.has_credentials && !editing.value)
const signedIn = computed(() => saved.value && accounts.snapshot?.sessions.classroom?.is_logged_in)
const busy = computed(() => saving.value || accounts.savingCredentials)
const canSave = computed(() => runtime.ready && !busy.value && !loginId.value &&
  (saved.value || (user.value.trim() && password.value)))
const autoOpenKey = 'auto_open_outputs_after_extract'
const autoOpen = ref<boolean>()
const showAutoOpen = computed(() => selected.value[0] && plugins.hasPage('processing') &&
  typeof settings.savedValues[autoOpenKey] === 'boolean' && !settings.isDirty)
const heading = ref<HTMLElement>()
const backwards = ref(false)

watch(() => props.welcome && runtime.ready && runtime.isDesktopBackend, ready => {
  if (!ready) return
  if (!accounts.loading) void accounts.fetchAccounts()
  if (!settings.loading && !settings.isDirty) void settings.fetchSettings()
}, { immediate: true })

function go(next: number) {
  if (next === 2 && !availableGroups.value.length) {
    void nextTick(finish)
    return
  }
  backwards.value = next < step.value
  password.value = ''
  error.value = ''
  step.value = next
  void nextTick(() => heading.value?.focus({ preventScroll: true }))
}

async function changeTray(event: Event) {
  const input = event.target as HTMLInputElement
  saving.value = true
  error.value = ''
  try {
    await runtime.setMinimizeToTray(input.checked)
  } catch {
    input.checked = runtime.trayBehavior.minimizeToTrayOnClose
    error.value = '无法更改关闭方式，请重试'
  } finally {
    saving.value = false
  }
}

function checkLogin(task?: TaskRecord) {
  if (!task || task.id !== loginId.value) return
  if (task.status === 'succeeded') {
    loginId.value = ''
    void accounts.fetchAccounts()
    if (step.value === 1) go(2)
  } else if (['failed', 'cancelled'].includes(task.status)) {
    loginId.value = ''
    error.value = task.error || '登录未完成，可稍后在课程录播中重试'
  }
}
watch(() => tasks.tasks.find(task => task.id === loginId.value), checkLogin)

async function save(login: boolean) {
  if (!canSave.value || accounts.loading) return
  saving.value = true
  error.value = ''
  try {
    if (!saved.value) {
      const ok = await accounts.saveCredentials(user.value, password.value)
      password.value = ''
      if (!ok) {
        error.value = '账号保存失败，请重试'
        return
      }
      editing.value = false
    }
    if (!login) return go(2)
    const { task } = await runtime.request<{ task: TaskRecord }>('/api/v1/plugins/classroom/auth/login', {
      method: 'POST', signal: AbortSignal.timeout(15000),
    })
    loginId.value = task.id
    checkLogin(tasks.tasks.find(item => item.id === task.id) ?? task)
  } catch {
    error.value = '未能确认登录状态，请在任务中查看'
  } finally {
    saving.value = false
  }
}

async function finish() {
  if (busy.value) return
  saving.value = true
  error.value = ''
  try {
    if (step.value === 2) {
      if (showAutoOpen.value && autoOpen.value !== undefined && autoOpen.value !== settings.savedValues[autoOpenKey]) {
        const result = await runtime.request<SettingsSaveResponse>('/api/v1/settings', {
          method: 'PUT', body: JSON.stringify({ values: { [autoOpenKey]: autoOpen.value } }),
          signal: AbortSignal.timeout(20000),
        })
        settings.savedValues[autoOpenKey] = result.values[autoOpenKey]
        settings.setFieldValue(autoOpenKey, result.values[autoOpenKey])
      }
      const ids = availableGroups.value.flatMap(group => selected.value[group.index] ? group.ids : [])
      localStorage.setItem('fc.favorites', ids.join(','))
      favorites.value = ids
    }
    localStorage.setItem('fc.onboarded', '1')
    emit('finish')
  } catch {
    error.value = '设置未保存，请重试'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="oobe open">
    <div v-if="failed" class="oobe-stage" role="alert">
      <h2 class="oobe-title">启动失败</h2>
      <div class="oobe-foot">
        <button @click="runtime.openManagedDir('logs')">查看日志</button>
        <button class="primary" @click="runtime.restartSidecar()">重试</button>
      </div>
    </div>
    <div v-else-if="!welcome" role="status"><span class="spin-ring" /> 正在启动…</div>
    <div v-else class="oobe-stage" role="dialog" aria-modal="true" aria-labelledby="setup-title">
      <div class="oobe-dots" role="progressbar" aria-label="快速设置" aria-valuemin="1" :aria-valuenow="step+1" :aria-valuemax="availableGroups.length ? 3 : 2">
        <i v-for="n in (availableGroups.length ? 3 : 2)" :key="n" :class="{active:n === step+1, done:n <= step}" />
      </div>
      <div :key="step" class="oobe-body" :class="{ backwards }">
        <h2 id="setup-title" ref="heading" tabindex="-1" class="oobe-title">
          {{ ['欢迎使用 FuckClassroom', '桂电账号', '常用功能'][step] }}
        </h2>
        <template v-if="step === 0">
          <div class="themes" role="group" aria-label="外观">
            <button v-for="item in themes" :key="item.id" :aria-pressed="theme === item.id"
              @click="item.id === 'auto' ? runtime.useSystemTheme() : runtime.setTheme(item.id)">
              <span :class="['preview', item.id]" aria-hidden="true"><i /><i /><i /></span>
              {{ item.label }}
            </button>
          </div>
          <label class="option">关闭窗口后留在后台
            <span class="switch">
              <input type="checkbox" role="switch" :checked="runtime.trayBehavior.minimizeToTrayOnClose"
                :disabled="busy || !runtime.ready" @change="changeTray" />
              <span class="switch-track" />
            </span>
          </label>
          <div class="oobe-foot">
            <button class="btn-ghost" :disabled="busy" @click="finish">跳过设置</button>
            <button class="primary" :disabled="busy" @click="go(1)">下一步</button>
          </div>
        </template>
        <form v-else-if="step === 1" @submit.prevent="save(plugins.hasPage('classroom') && !signedIn)">
          <div v-if="saved" class="option">
            <NavIcon name="accounts" />
            <strong class="account">{{ accounts.snapshot?.username || '已保存账号' }}</strong>
            <button type="button" class="btn-ghost" :disabled="busy || !!loginId" @click="editing = true; error = ''">更换账号</button>
          </div>
          <template v-else>
            <label>学号<input v-model="user" required maxlength="256" autocomplete="username" :disabled="busy" /></label>
            <label>统一身份认证密码<input v-model="password" required maxlength="4096" type="password" autocomplete="current-password" :disabled="busy" /></label>
          </template>
          <p class="oobe-copy" role="status">
            {{ loginId ? '正在登录课程录播，可继续设置。' : signedIn ? '课程录播已登录' :
              saved ? '账号已保存在本机' : '账号和密码加密保存在本机。' }}
          </p>
          <div class="oobe-foot">
            <button type="button" :disabled="busy" @click="go(0)">上一步</button>
            <button v-if="!signedIn && !loginId" type="button" class="btn-ghost" :disabled="busy" @click="go(2)">稍后设置</button>
            <button v-if="loginId" type="button" class="primary" @click="go(2)">继续设置</button>
            <button v-else type="submit" class="primary" :disabled="!canSave || accounts.loading">
              {{ busy ? '处理中…' : !runtime.ready ? '准备中…' : signedIn ? '继续' :
                plugins.hasPage('classroom') ? (saved ? '登录课程录播' : '保存并登录') : (saved ? '继续' : '保存并继续') }}
            </button>
          </div>
        </form>
        <template v-else>
          <p class="oobe-copy">选中的功能会排在侧栏前面。</p>
          <div class="list-group">
            <label v-for="group in availableGroups" :key="group.label" class="list-row clickable">
              <NavIcon :name="group.ids[0]" />
              <span class="row-main">{{ group.label }}</span>
              <input v-model="selected[group.index]" :disabled="busy" type="checkbox" />
            </label>
          </div>
          <label v-if="showAutoOpen" class="option">提取文字后打开结果
            <span class="switch">
              <input type="checkbox" role="switch" :disabled="busy"
                :checked="autoOpen ?? Boolean(settings.savedValues[autoOpenKey])"
                @change="autoOpen = ($event.target as HTMLInputElement).checked" />
              <span class="switch-track" />
            </span>
          </label>
          <div class="oobe-foot">
            <button :disabled="busy" @click="go(1)">上一步</button>
            <button class="primary" :disabled="busy" @click="finish">{{ busy ? '保存中…' : '完成设置' }}</button>
          </div>
        </template>
        <div v-if="error" class="inline-alert" role="alert">{{ error }}</div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.oobe-body.backwards { animation-name: slide-in-back; }
.oobe-title:focus { outline: none; }
.themes { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
.themes button { display: grid; grid-template-columns: 1fr; justify-content: stretch; gap: 9px; padding: 6px 6px 9px; background: none; border: 1px solid transparent; box-shadow: none; }
.themes button[aria-pressed=true] { border-color: var(--primary); background: var(--primary-soft); }
.preview {
  --paper: #fff; --rail: #e5ebf1; --line: #ced7e1;
  display: grid; width: 100%; gap: 7px; padding: 14px 12px 14px 34%; border-radius: 4px;
  background: linear-gradient(to right, var(--rail) 26%, var(--paper) 26%);
  border: 1px solid var(--border);
}
.preview.dark { --paper: #26292e; --rail: #363a40; --line: #555d68; }
.preview.auto {
  background: linear-gradient(to right, var(--rail) 26%, var(--paper) 26% 50%, #26292e 50%);
}
.preview i { height: 5px; background: var(--line); border-radius: 2px; }
.preview i:first-child { width: 60%; background: var(--primary); }
.preview i:last-child { width: 78%; }
.option, .oobe-foot { display: flex; align-items: center; gap: 8px; }
.option { min-height: 36px; justify-content: space-between; }
.account { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.oobe-foot > :first-child { margin-right: auto; }
.oobe-foot .primary { min-width: 106px; }
form { display: grid; gap: 16px; }
form label { display: grid; gap: 6px; }
.list-row input { width: 17px; height: 17px; }
</style>
