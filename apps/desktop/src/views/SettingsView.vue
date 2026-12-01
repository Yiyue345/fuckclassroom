<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import type { SettingFieldSchema, SettingsSectionSchema } from '../bridge'
import { useRuntimeStore } from '../stores/runtime'
import { useSettingsStore } from '../stores/settings'

const runtime = useRuntimeStore()
const settingsStore = useSettingsStore()

const settingsPageRef = ref<HTMLElement | null>(null)
const activeSectionId = ref('')
const revealedSecrets = ref<Record<string, boolean>>({})

let scrollContainer: HTMLElement | null = null
let rafId: number | null = null
let lockUntil = 0

const sections = computed<SettingsSectionSchema[]>(() => settingsStore.schema)

function isReadOnly(field: SettingFieldSchema): boolean {
  return Boolean(field.read_only || field.type === 'read_only')
}

function isReadOnlySection(section: SettingsSectionSchema): boolean {
  return section.fields.length > 0 && section.fields.every((field) => isReadOnly(field))
}

function formatBytes(raw: unknown): string {
  const bytes = Number(raw)
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  return `${value >= 100 || idx === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[idx]}`
}

function formatReadOnlyValue(field: SettingFieldSchema): { primary: string; secondary: string } {
  const raw = settingsStore.savedValues[field.name]
  if (field.name === 'cache_total_bytes' || field.name.endsWith('_bytes')) {
    const num = Number(raw ?? 0)
    return {
      primary: formatBytes(num),
      secondary: Number.isFinite(num) ? `${num.toLocaleString()} 字节` : '',
    }
  }
  if (field.name === 'cache_file_count') {
    const num = Number(raw ?? 0)
    return {
      primary: `${Number.isFinite(num) ? num.toLocaleString() : 0} 个`,
      secondary: '位于本地受管缓存目录',
    }
  }
  return {
    primary: raw == null || raw === '' ? '—' : String(raw),
    secondary: '',
  }
}

function lineCount(name: string): number {
  const raw = settingsStore.draftValues[name]
  if (typeof raw !== 'string') return 0
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean).length
}

function numberRangeHint(field: SettingFieldSchema): string {
  const hasMin = typeof field.min === 'number'
  const hasMax = typeof field.max === 'number'
  if (hasMin && hasMax) return `范围 ${field.min} – ${field.max}`
  if (hasMin) return `最小 ${field.min}`
  if (hasMax) return `最大 ${field.max}`
  return ''
}

function toggleSecretReveal(name: string) {
  revealedSecrets.value = {
    ...revealedSecrets.value,
    [name]: !revealedSecrets.value[name],
  }
}

function resolveScrollContainer(): HTMLElement | null {
  const root = settingsPageRef.value
  if (!root) return null
  return (root.closest('.stage-content') as HTMLElement | null) ?? document.documentElement
}

function updateActiveSectionFromScroll() {
  if (!sections.value.length) return
  if (performance.now() < lockUntil) return
  const container = scrollContainer ?? resolveScrollContainer()
  if (!container) return

  const isDoc = container === document.documentElement
  const containerTop = isDoc ? 0 : container.getBoundingClientRect().top
  const scrollTop = isDoc ? window.scrollY : container.scrollTop
  const clientHeight = isDoc ? window.innerHeight : container.clientHeight
  const scrollHeight = container.scrollHeight

  if (scrollTop + clientHeight >= scrollHeight - 8 && scrollHeight > clientHeight + 8) {
    activeSectionId.value = sections.value[sections.value.length - 1].id
    return
  }

  const threshold = containerTop + 96
  let current = sections.value[0].id
  for (const section of sections.value) {
    const el = document.getElementById(`setting-section-${section.id}`)
    if (!el) continue
    if (el.getBoundingClientRect().top <= threshold) {
      current = section.id
    } else {
      break
    }
  }
  activeSectionId.value = current
}

function handleScroll() {
  if (rafId !== null) return
  rafId = window.requestAnimationFrame(() => {
    rafId = null
    updateActiveSectionFromScroll()
  })
}

function detachScrollSpy() {
  if (scrollContainer) {
    scrollContainer.removeEventListener('scroll', handleScroll)
    scrollContainer = null
  }
  window.removeEventListener('scroll', handleScroll)
  window.removeEventListener('resize', handleScroll)
  if (rafId !== null) {
    window.cancelAnimationFrame(rafId)
    rafId = null
  }
}

function attachScrollSpy() {
  detachScrollSpy()
  scrollContainer = resolveScrollContainer()
  if (scrollContainer && scrollContainer !== document.documentElement) {
    scrollContainer.addEventListener('scroll', handleScroll, { passive: true })
  } else {
    window.addEventListener('scroll', handleScroll, { passive: true })
  }
  window.addEventListener('resize', handleScroll, { passive: true })
  updateActiveSectionFromScroll()
}

function scrollToSection(sectionId: string) {
  activeSectionId.value = sectionId
  lockUntil = performance.now() + 650
  const el = document.getElementById(`setting-section-${sectionId}`)
  el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

watch(
  sections,
  (list) => {
    if (list.length && !list.some((item) => item.id === activeSectionId.value)) {
      activeSectionId.value = list[0].id
    }
    if (list.length) {
      void nextTick(() => attachScrollSpy())
    }
  },
  { immediate: true },
)

watch(
  () => runtime.ready,
  (ready) => {
    if (ready && runtime.isDesktopBackend && !settingsStore.schema.length && !settingsStore.loading) {
      void settingsStore.fetchSettings()
    }
  },
)

onMounted(() => {
  if (runtime.ready && runtime.isDesktopBackend) {
    void settingsStore.fetchSettings()
  }
  void nextTick(() => attachScrollSpy())
})

onUnmounted(() => {
  detachScrollSpy()
})
</script>

<template>
  <div ref="settingsPageRef" class="settings-page">
    <div v-if="settingsStore.loadError" class="inline-alert" role="alert">
      <span>加载设置项失败：{{ settingsStore.loadError }}</span>
      <button type="button" class="btn-ghost" @click="settingsStore.fetchSettings()">重试</button>
    </div>

    <div v-if="settingsStore.loading && !sections.length" class="card empty-state">
      <h3>正在加载设置清单…</h3>
      <p>正在从当前已启用的插件收集声明式配置 Schema 与本地配置值。</p>
    </div>

    <div v-else-if="!sections.length" class="card empty-state">
      <h3>暂无可配置的设置项</h3>
      <p>请确认本地后端已连接且至少启用了一个声明设置面板的插件。</p>
      <button type="button" class="btn-subtle" :disabled="!runtime.ready" @click="settingsStore.fetchSettings()">
        重新加载
      </button>
    </div>

    <div v-else class="settings-layout">
      <!-- Sticky Section Navigation -->
      <aside class="settings-nav-wrap" aria-label="设置分组导航">
        <nav class="settings-nav card">
          <div class="settings-nav-head">
            <span>配置分组</span>
            <button
              type="button"
              class="btn-micro"
              :disabled="settingsStore.loading || settingsStore.saving"
              title="重新读取本地配置文件"
              @click="settingsStore.fetchSettings()"
            >
              刷新
            </button>
          </div>
          <button
            v-for="section in sections"
            :key="section.id"
            type="button"
            class="settings-nav-item"
            :class="{ active: activeSectionId === section.id }"
            @click="scrollToSection(section.id)"
          >
            <span class="settings-nav-label">{{ section.title }}</span>
            <span
              v-if="settingsStore.dirtyBySection[section.id]"
              class="seg-badge"
              :title="`${settingsStore.dirtyBySection[section.id]} 项未保存更改`"
            >
              {{ settingsStore.dirtyBySection[section.id] }}
            </span>
          </button>
        </nav>
      </aside>

      <!-- Declarative Settings Sections -->
      <div class="settings-content">
        <section
          v-for="section in sections"
          :id="`setting-section-${section.id}`"
          :key="section.id"
          class="card settings-section-card"
        >
          <div class="card-head">
            <div>
              <h2>{{ section.title }}</h2>
              <p v-if="section.description">{{ section.description }}</p>
            </div>
            <button
              v-if="section.id === 'storage'"
              type="button"
              class="btn-subtle btn-compact"
              @click="runtime.openManagedDir('data')"
            >
              打开数据目录
            </button>
          </div>

          <!-- Read-only Metrics Grid (e.g. Storage Cache) -->
          <div v-if="isReadOnlySection(section)" class="readonly-metrics-grid">
            <div v-for="field in section.fields" :key="field.name" class="readonly-metric-box">
              <span class="metric-label">{{ field.label }}</span>
              <strong class="readonly-metric-value">{{ formatReadOnlyValue(field).primary }}</strong>
              <span v-if="formatReadOnlyValue(field).secondary" class="readonly-metric-sub">
                {{ formatReadOnlyValue(field).secondary }}
              </span>
            </div>
          </div>

          <!-- Empty fields fallback -->
          <p v-else-if="!section.fields.length" class="settings-empty-note">
            该分组当前没有可编辑字段。
          </p>

          <!-- Declarative Field List -->
          <div v-else class="settings-fields">
            <div
              v-for="field in section.fields"
              :key="field.name"
              class="setting-row"
              :class="{
                'is-boolean': field.type === 'boolean',
                'is-dirty': settingsStore.isFieldDirty(field),
                'has-error': Boolean(settingsStore.validationErrors[field.name]),
              }"
            >
              <!-- Read-only field inline -->
              <template v-if="isReadOnly(field)">
                <div class="setting-label-col">
                  <span class="field-label">{{ field.label }}</span>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <div class="readonly-inline-value">
                    <strong>{{ formatReadOnlyValue(field).primary }}</strong>
                    <span v-if="formatReadOnlyValue(field).secondary">
                      ({{ formatReadOnlyValue(field).secondary }})
                    </span>
                  </div>
                </div>
              </template>

              <!-- Boolean Switch -->
              <template v-else-if="field.type === 'boolean'">
                <div class="setting-label-col">
                  <label :for="`setting-${field.name}`" class="field-label">
                    {{ field.label }}
                    <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                  </label>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col setting-control-end">
                  <label class="switch">
                    <input
                      :id="`setting-${field.name}`"
                      type="checkbox"
                      :checked="Boolean(settingsStore.draftValues[field.name])"
                      :disabled="settingsStore.saving"
                      @change="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).checked)"
                    >
                    <span class="switch-track" aria-hidden="true" />
                  </label>
                </div>
              </template>

              <!-- Password / Secret Field -->
              <template v-else-if="field.secret || field.type === 'password'">
                <div class="setting-label-col">
                  <div class="field-label-row">
                    <label :for="`setting-${field.name}`" class="field-label">
                      {{ field.label }}
                      <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="将更新密钥" />
                    </label>
                    <span class="status-pill" :class="field.has_value ? 'tone-green' : 'tone-neutral'">
                      {{ field.has_value ? '已配置密钥' : '未配置' }}
                    </span>
                  </div>
                  <p class="field-hint">
                    {{ field.description || '留空以保留当前已保存的密钥；仅在输入新内容时覆盖保存。' }}
                  </p>
                </div>
                <div class="setting-control-col">
                  <div class="input-with-action">
                    <input
                      :id="`setting-${field.name}`"
                      :type="revealedSecrets[field.name] ? 'text' : 'password'"
                      class="text-input"
                      autocomplete="off"
                      :value="String(settingsStore.draftValues[field.name] ?? '')"
                      :placeholder="field.has_value ? '••••••••（留空保持不变）' : '请输入密钥'"
                      :disabled="settingsStore.saving"
                      @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).value)"
                    >
                    <button
                      type="button"
                      class="btn-subtle btn-compact"
                      @click="toggleSecretReveal(field.name)"
                    >
                      {{ revealedSecrets[field.name] ? '隐藏' : '显示' }}
                    </button>
                  </div>
                  <p v-if="settingsStore.validationErrors[field.name]" class="field-error">
                    {{ settingsStore.validationErrors[field.name] }}
                  </p>
                </div>
              </template>

              <!-- Select Field -->
              <template v-else-if="field.type === 'select'">
                <div class="setting-label-col">
                  <label :for="`setting-${field.name}`" class="field-label">
                    {{ field.label }}
                    <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                  </label>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <select
                    :id="`setting-${field.name}`"
                    class="select-input"
                    :value="String(settingsStore.draftValues[field.name] ?? '')"
                    :disabled="settingsStore.saving"
                    @change="settingsStore.setFieldValue(field.name, ($event.target as HTMLSelectElement).value)"
                  >
                    <option v-for="opt in (field.options ?? [])" :key="opt" :value="opt">
                      {{ opt }}
                    </option>
                  </select>
                  <p v-if="settingsStore.validationErrors[field.name]" class="field-error">
                    {{ settingsStore.validationErrors[field.name] }}
                  </p>
                </div>
              </template>

              <!-- Number Field -->
              <template v-else-if="field.type === 'number'">
                <div class="setting-label-col">
                  <div class="field-label-row">
                    <label :for="`setting-${field.name}`" class="field-label">
                      {{ field.label }}
                      <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                    </label>
                    <span v-if="numberRangeHint(field)" class="field-range-badge">
                      {{ numberRangeHint(field) }}
                    </span>
                  </div>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <input
                    :id="`setting-${field.name}`"
                    type="number"
                    step="1"
                    class="text-input text-input-num"
                    :min="field.min"
                    :max="field.max"
                    :value="settingsStore.draftValues[field.name] ?? ''"
                    :disabled="settingsStore.saving"
                    @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).value)"
                  >
                  <p v-if="settingsStore.validationErrors[field.name]" class="field-error">
                    {{ settingsStore.validationErrors[field.name] }}
                  </p>
                </div>
              </template>

              <!-- String List Field -->
              <template v-else-if="field.type === 'string_list'">
                <div class="setting-label-col">
                  <div class="field-label-row">
                    <label :for="`setting-${field.name}`" class="field-label">
                      {{ field.label }}
                      <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                    </label>
                    <span class="field-range-badge">当前 {{ lineCount(field.name) }} 项</span>
                  </div>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <textarea
                    :id="`setting-${field.name}`"
                    rows="4"
                    class="textarea-input"
                    placeholder="每行输入一项"
                    :value="String(settingsStore.draftValues[field.name] ?? '')"
                    :disabled="settingsStore.saving"
                    @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLTextAreaElement).value)"
                  />
                  <p v-if="settingsStore.validationErrors[field.name]" class="field-error">
                    {{ settingsStore.validationErrors[field.name] }}
                  </p>
                </div>
              </template>

              <!-- Default Text Field -->
              <template v-else>
                <div class="setting-label-col">
                  <label :for="`setting-${field.name}`" class="field-label">
                    {{ field.label }}
                    <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                  </label>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <input
                    :id="`setting-${field.name}`"
                    type="text"
                    class="text-input"
                    :value="String(settingsStore.draftValues[field.name] ?? '')"
                    :disabled="settingsStore.saving"
                    @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).value)"
                  >
                  <p v-if="settingsStore.validationErrors[field.name]" class="field-error">
                    {{ settingsStore.validationErrors[field.name] }}
                  </p>
                </div>
              </template>
            </div>
          </div>
        </section>

        <!-- Sticky Unsaved Changes Bar -->
        <div
          v-if="settingsStore.isDirty || settingsStore.saveError"
          class="settings-save-bar"
          role="region"
          aria-label="未保存设置操作栏"
        >
          <div class="save-bar-copy">
            <span class="status-dot" :class="settingsStore.saveError ? 'error' : ''" />
            <span v-if="settingsStore.saveError" class="text-danger">{{ settingsStore.saveError }}</span>
            <span v-else>
              共有 <strong>{{ settingsStore.dirtyCount }}</strong> 项未保存更改（仅提交已修改字段）
            </span>
          </div>
          <div class="action-btns">
            <button
              type="button"
              class="btn-subtle"
              :disabled="settingsStore.saving"
              @click="settingsStore.resetDraft()"
            >
              放弃更改
            </button>
            <button
              type="button"
              class="primary"
              :disabled="settingsStore.saving || !settingsStore.isDirty"
              @click="settingsStore.saveSettings()"
            >
              {{ settingsStore.saving ? '正在保存…' : '保存设置' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
