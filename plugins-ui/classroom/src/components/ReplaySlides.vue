<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watchEffect } from 'vue'
import type { PluginUiClient } from '@fuckclassroom/plugin-ui-sdk'
import '../../../../fuckclassroom/plugins/classroom/static/ppt_renderer.js'

declare global {
  interface Window { parseClassroomPpt: (buffer: ArrayBuffer) => Promise<SVGSVGElement[]> }
}

const props = defineProps<{client: PluginUiClient; courseId: string; lessonId: string}>()
const panel = ref<HTMLElement>()
const stage = ref<HTMLElement>()
const page = ref(0)
const count = ref(0)
const status = ref('正在加载课件…')
const file = ref('')
const controller = new AbortController()
let slides: SVGSVGElement[] = []
onMounted(async () => {
  try {
    const path = '/api/v1/plugins/classroom/courses/' + encodeURIComponent(props.courseId)
      + '/lessons/' + encodeURIComponent(props.lessonId) + '/ppt'
    const response = await fetch(path, {
      headers: { Authorization: 'Bearer ' + props.client.getScopedToken() },
      signal: controller.signal, credentials: 'omit', redirect: 'error',
    })
    if (response.status === 409) {
      status.value = '未登录且本地未缓存课件'
      return
    }
    if (!response.ok) throw new Error('读取失败')
    const buffer = await response.arrayBuffer()
    if (controller.signal.aborted) return
    file.value = URL.createObjectURL(new Blob([buffer]))
    slides = await window.parseClassroomPpt(buffer)
    count.value = slides.length
    status.value = ''
  } catch {
    status.value = '无法预览课件，请下载原文件'
  }
})
watchEffect(() => {
  if (count.value) stage.value?.replaceChildren(slides[page.value]!)
})
onBeforeUnmount(() => {
  controller.abort()
  if (file.value) URL.revokeObjectURL(file.value)
})
async function fullscreen() {
  if (document.fullscreenElement) await document.exitFullscreen()
  else await panel.value?.requestFullscreen()
  panel.value?.focus()
}
</script>
<template>
  <section ref="panel" tabindex="0" aria-label="课件"
    @keydown.left.prevent="page = Math.max(0, page - 1)"
    @keydown.right.prevent="page = Math.max(0, Math.min(count - 1, page + 1))">
    <nav>
      <button :disabled="!page" @click="page--">上一页</button>
      <span v-if="count">{{ page + 1 }} / {{ count }}</span>
      <button :disabled="page + 1 >= count" @click="page++">下一页</button>
      <button @click="fullscreen">全屏</button>
      <a v-if="file" :href="file" :download="lessonId + '.pptx'">下载原文件</a>
    </nav>
    <p v-if="status">{{ status }}</p>
    <div ref="stage" class="stage"></div>
  </section>
</template>
<style scoped>
section { display:flex; flex-direction:column; gap:8px }
section:fullscreen { background:#15171b; color:white; padding:12px }
nav { display:flex; flex-wrap:wrap; align-items:center; gap:10px }
button,a { font:inherit; color:inherit; background:none; border:none; cursor:pointer }
button:disabled { opacity:.45 }
.stage { flex:1; min-height:0 }
.stage :deep(svg) { width:100%; height:100%; display:block }
.stage :deep(.ppt-text-box) {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  overflow: hidden;
  padding: 0;
  color: #111;
  font-family: var(--font-sans);
  white-space: pre-wrap;
  word-break: break-word;
}

.stage :deep(.ppt-text-box p) {
  margin: 0;
  padding: 0;
  line-height: 1.18;
}
</style>
