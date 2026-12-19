<script setup lang="ts">
defineProps<{ name: string }>()
</script>

<template>
  <span class="nav-ico" aria-hidden="true">
    <svg v-if="name === 'home'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"><path d="M2.5 7.2L8 2.5l5.5 4.7V13.5h-3.8V9.8H6.3v3.7H2.5V7.2z"/></svg>
    <svg v-else-if="name === 'tasks'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><path d="M2.5 4.5h11M2.5 8h7.5M2.5 11.5h5"/><circle cx="12.2" cy="11.2" r="2.1"/></svg>
    <svg v-else-if="name === 'plugins'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><rect x="2.5" y="2.5" width="4.8" height="4.8" rx="1.1"/><rect x="8.7" y="2.5" width="4.8" height="4.8" rx="1.1"/><rect x="2.5" y="8.7" width="4.8" height="4.8" rx="1.1"/><rect x="8.7" y="8.7" width="4.8" height="4.8" rx="1.1"/></svg>
    <svg v-else-if="name === 'accounts'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><circle cx="8" cy="5.5" r="2.6"/><path d="M3.2 13.5c.8-2.3 2.5-3.4 4.8-3.4s4 1.1 4.8 3.4" stroke-linecap="round"/></svg>
    <svg v-else-if="name === 'settings'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><circle cx="8" cy="8" r="2.2"/><path d="M8 2v1.5M8 12.5V14M2 8h1.5M12.5 8H14M3.8 3.8l1 1M11.2 11.2l1 1M12.2 3.8l-1 1M4.8 11.2l-1 1" stroke-linecap="round"/></svg>
    <svg v-else-if="name === 'classroom'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><rect x="2" y="3" width="12" height="8.5" rx="1.5"/><path d="M6.8 5.6l3 1.7-3 1.7V5.6z" fill="currentColor" stroke="none"/><path d="M5.5 13.5h5" stroke-linecap="round"/></svg>
    <svg v-else-if="name === 'processing'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><path d="M4 2.5h5.5L12.5 5.5v8H4v-11z"/><path d="M6 8h4M6 10.5h3"/></svg>
    <svg v-else-if="name === 'transcription'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><rect x="6" y="2.2" width="4" height="6.8" rx="2"/><path d="M3.8 7.5a4.2 4.2 0 0 0 8.4 0M8 11.7v2.1M5.8 13.8h4.4"/></svg>
    <svg v-else-if="name === 'ocr'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><path d="M2.5 5.2V3.5a1 1 0 0 1 1-1h1.7M10.8 2.5h1.7a1 1 0 0 1 1 1v1.7M13.5 10.8v1.7a1 1 0 0 1-1 1h-1.7M5.2 13.5H3.5a1 1 0 0 1-1-1v-1.7"/><path d="M5 8h6"/></svg>
    <svg v-else-if="name === 'ai_summary'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round"><path d="M8 2.2l1.4 4.1 4.1 1.7-4.1 1.4L8 13.8l-1.4-4.4-4.1-1.4 4.1-1.7L8 2.2z"/></svg>
    <svg v-else-if="name === 'attendance'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45"><rect x="2.5" y="2.5" width="4" height="4" rx=".8"/><rect x="9.5" y="2.5" width="4" height="4" rx=".8"/><rect x="2.5" y="9.5" width="4" height="4" rx=".8"/><path d="M9.5 9.5h2v2h-2zM12 12h1.5v1.5H12z"/></svg>
    <svg v-else-if="name === 'course_selection'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><rect x="2.2" y="3" width="11.6" height="10.5" rx="1.5"/><path d="M2.2 6.5h11.6M5.5 9.8l1.6 1.5 3.3-3.2"/></svg>
    <svg v-else-if="name === 'lab_selection'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2.5h4M7 2.5v3.8L3.4 12.2a1 1 0 0 0 .9 1.5h7.4a1 1 0 0 0 .9-1.5L9 6.3V2.5"/></svg>
    <svg v-else-if="name === 'dev'" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round"><path d="M5.5 4.5L2 8l3.5 3.5M10.5 4.5L14 8l-3.5 3.5"/></svg>
    <svg v-else-if="name === 'chev'" class="chev" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 6l4 4 4-4"/></svg>
    <svg v-else width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor"><rect x="2" y="2" width="12" height="12" rx="2"/></svg>
  </span>
</template>
