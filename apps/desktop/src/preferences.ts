import { ref, watch } from 'vue'

export const diagnostics = ref(localStorage.getItem('fc.diagnostics') === 'true')
watch(diagnostics, enabled => localStorage.setItem('fc.diagnostics', String(enabled)))

export const groups = [
  { label: '课程回放与笔记整理', ids: ['classroom', 'processing', 'transcription', 'ocr', 'ai_summary'] },
  { label: '本科与实验选课', ids: ['course_selection', 'lab_selection'] },
  { label: '直播签到助手', ids: ['attendance'] },
]
export const favorites = ref((localStorage.getItem('fc.favorites') ?? groups.flatMap(g => g.ids).join(',')).split(','))
