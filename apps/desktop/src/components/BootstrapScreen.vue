<script setup lang="ts">
import { computed, ref } from 'vue'
import { favorites, groups } from '../preferences'
import { useAccountsStore } from '../stores/accounts'
import { useRuntimeStore } from '../stores/runtime'
import NavIcon from './NavIcon.vue'

defineProps<{ welcome: boolean }>()
const emit = defineEmits<{ finish: [] }>()
const runtime = useRuntimeStore()
const accounts = useAccountsStore()
const step = ref(0)
const user = ref('')
const password = ref('')
const failed = computed(() => runtime.bootstrap.phase === 'failed' || (runtime.connectionError && !runtime.ready && !runtime.syncing))
const selected = ref(groups.map(group => favorites.value.includes(group.ids[0])))
const error = ref(false)

async function save() {
  if (!runtime.ready || accounts.savingCredentials || !user.value.trim() || !password.value) return
  error.value = !(await accounts.saveCredentials(user.value, password.value))
  password.value = ''
  if (!error.value) step.value = 2
}
function finish() {
  if (step.value === 2) {
    favorites.value = groups.flatMap((group,i) => selected.value[i] ? group.ids : [])
    localStorage.setItem('fc.favorites', favorites.value.join(','))
    runtime.pushToast('设置完成', 'success')
  }
  localStorage.setItem('fc.onboarded', '1')
  emit('finish')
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
    <div v-else class="oobe-stage">
      <div class="oobe-dots"><i v-for="n in 3" :key="n" :class="{active:n === step+1, done:n <= step}" /></div>
      <div v-if="step === 0" class="oobe-body">
        <h2 class="oobe-title">欢迎使用 FuckClassroom</h2>
        <div class="list-group">
          <div class="list-row"><NavIcon name="classroom" />看直播与回放</div>
          <div class="list-row"><NavIcon name="ai_summary" />整理课程笔记</div>
          <div class="list-row"><NavIcon name="course_selection" />选课与空位候补</div>
        </div>
        <div class="oobe-foot">
          <button class="btn-ghost" @click="finish">跳过</button>
          <button class="primary" @click="step++">开始设置</button>
        </div>
      </div>
      <form v-else-if="step === 1" class="oobe-body" @submit.prevent="save">
        <h2 class="oobe-title">登录桂电账号</h2>
        <input v-model="user" required autocomplete="username" aria-label="学号" placeholder="学号" />
        <input v-model="password" required type="password" autocomplete="current-password" aria-label="密码" placeholder="统一身份认证密码" />
        <span>保存后，使用相关功能时会自动登录。</span>
        <span v-if="error" role="alert">保存失败，请重试</span>
        <div class="oobe-foot">
          <button type="button" :disabled="accounts.savingCredentials" @click="password = ''; step--">上一步</button>
          <button type="button" :disabled="accounts.savingCredentials" @click="password = ''; step++">稍后再说</button>
          <button class="primary" :disabled="!runtime.ready || accounts.savingCredentials || !user.trim() || !password">
            {{ accounts.savingCredentials ? '保存中…' : runtime.ready ? '保存并继续' : '准备中…' }}
          </button>
        </div>
      </form>
      <div v-else class="oobe-body">
        <h2 class="oobe-title">选择常用功能</h2>
        <label v-for="(group,i) in groups" :key="group.label" class="oobe-choice" :class="{selected:selected[i]}">
          {{ group.label }}<input v-model="selected[i]" type="checkbox" />
        </label>
        <div class="oobe-foot">
          <button @click="step--">上一步</button>
          <button class="primary" @click="finish">进入应用</button>
        </div>
      </div>
    </div>
  </div>
</template>
