<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'
import { taskResult } from '../taskResult'

const props = defineProps<{ items: { label: string; url: string }[] }>()
const emit = defineEmits<{ close: [] }>()
const runtime = useRuntimeStore()
const tasks = useTasksStore()
const router = useRouter()
const dialog = ref<HTMLDialogElement>()
const query = ref('')
const index = ref(0)
const courses = ref<{id:string; title:string}[]>([])
type Note = { name: string; course_title?: string; lesson_title?: string }
const notes = ref<Note[]>([])
const abort = new AbortController()
const matches = computed(() => [
  ...props.items,
  ...notes.value.map(file => ({
    label: [file.course_title, file.lesson_title, file.name].filter(Boolean).join(' · '),
    url: '/plugin/classroom?tab=downloads&q=' + encodeURIComponent((file.lesson_title || file.name).slice(0, 120)),
  })),
  ...courses.value.map(c => ({label:c.title, url:'/plugin/classroom?course_id=' + encodeURIComponent(c.id)})),
  ...tasks.tasks.map(t => ({label:t.title, url:taskResult(t.result_url) || '/tasks'})),
].filter(item => item.label.toLowerCase().includes(query.value.trim().toLowerCase())).slice(0, 80))
watch(query, () => { index.value = 0 })

function move(delta: number) {
  const size = matches.value.length
  if (!size) return
  index.value = (index.value + delta + size) % size
  void nextTick(() => dialog.value?.querySelector('.sel')?.scrollIntoView({ block:'nearest' }))
}
function open(i: number) {
  const item = matches.value[i]
  if (!item) return
  emit('close')
  void router.push(item.url)
}
onMounted(async () => {
  void runtime.setOverlayOpen(true)
  dialog.value?.showModal()
  if (props.items.some(item => item.url === '/plugin/classroom')) {
    void runtime.request<{files:Note[]}>('/api/v1/plugins/classroom/downloads', {signal:abort.signal})
      .then(data => { notes.value = data.files.filter(file => /\.(md|txt)$/i.test(file.name)) })
      .catch(() => { notes.value = [] })
    const result = await runtime.request<{courses:typeof courses.value}>('/api/v1/plugins/classroom/overview', {signal:abort.signal}).catch(() => null)
    courses.value = result?.courses ?? []
  }
})
onUnmounted(() => {
  abort.abort()
  void runtime.setOverlayOpen(false)
})
</script>

<template>
  <dialog ref="dialog" class="cmd-box" aria-label="搜索" @cancel="emit('close')" @click.self="emit('close')"
    @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)">
    <div class="cmd-top">
      <input v-model="query" autofocus class="cmd-in" placeholder="搜索课程、笔记或功能" @keydown.enter.prevent="open(index)" />
      <button class="kbd" @click="emit('close')">Esc</button>
    </div>
    <div class="cmd-list">
      <button v-for="(item,i) in matches" :key="i" class="cmd-row" :class="{sel:i === index}" @click="open(i)">{{ item.label }}</button>
      <div v-if="!matches.length" class="list-row">没有找到结果</div>
    </div>
  </dialog>
</template>
