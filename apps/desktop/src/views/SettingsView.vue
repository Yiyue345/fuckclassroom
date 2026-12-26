<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { PluginSettingsSection, SettingFieldSchema, SettingsSectionSchema } from '../bridge'
import MigrationCard from '../components/MigrationCard.vue'
import { diagnostics } from '../preferences'
import { usePluginHostStore } from '../stores/pluginHost'
import { useRuntimeStore } from '../stores/runtime'
import { useSettingsStore } from '../stores/settings'
import AboutView from './AboutView.vue'

const route = useRoute()
const router = useRouter()
const runtime = useRuntimeStore()
const settingsStore = useSettingsStore()
const pluginHost = usePluginHostStore()

const revealedSecrets = ref<Record<string, boolean>>({})

const clearing = ref(false)
async function clearCache() {
  if (clearing.value || !window.confirm('确认清除课程与资源缓存？')) return
  clearing.value = true
  try {
    await runtime.request('/api/v1/settings/cache/clear', { method: 'POST' })
    runtime.pushToast('缓存已清除', 'success')
    await settingsStore.fetchSettings()
  } catch (error) {
    runtime.pushToast(String(error), 'error')
  } finally {
    clearing.value = false
  }
}

type ModelInfo = {
  models: { model: string; installed: boolean }[]
  compute_types: { cpu: string[]; cuda: string[] }
  auto_device: string
  cuda_available: boolean
}
const modelInfo = ref<ModelInfo>()
const terms = ref<{ id: string; year: string; season: string }[]>([])
const precisions = computed(() => {
  const info = modelInfo.value
  const device = settingsStore.draftValues.asr_device
  const cuda = device === 'cuda' || (device === 'auto' && info?.auto_device === 'cuda')
  return info?.compute_types[cuda ? 'cuda' : 'cpu'] ?? []
})
watch(
  () => [runtime.ready, settingsStore.schema] as const,
  ([ready, schema]) => {
    if (!ready) return
    const fields = schema.flatMap((s) => s.fields.map((f) => f.name))
    if (fields.includes('asr_model')) {
      void runtime
        .request<ModelInfo>('/api/v1/plugins/transcription/status', { signal: AbortSignal.timeout(30000) })
        .then((data) => {
          modelInfo.value = data
        })
        .catch(() => {
          modelInfo.value = undefined
        })
    }
    if (fields.includes('default_term_id')) {
      void runtime
        .request<{ terms: typeof terms.value }>('/api/v1/plugins/classroom/overview')
        .then((data) => {
          terms.value = data.terms
        })
        .catch(() => {
          terms.value = []
        })
    }
  },
  { immediate: true },
)

const CUSTOM_SECTION_IDS = new Set(['appearance', 'storage'])

const sections = computed<SettingsSectionSchema[]>(() =>
  settingsStore.schema.filter(
    (section) => section.fields.length > 0 || CUSTOM_SECTION_IDS.has(section.id),
  ),
)

function sectionTitle(section: SettingsSectionSchema): string {
  return section.id === 'storage' ? '存储与高级' : section.title
}

function asrModelOptionLabel(model: { model: string; installed: boolean }): string {
  const status = model.installed ? '已安装' : '未安装'
  return model.model === 'large-v3' ? `推荐 · ${status}` : status
}

function formatTermLabel(term: { id: string; year?: string | number | null; season?: string | number | null }): string {
  const year = term.year != null ? String(term.year).trim() : ''
  const season = term.season != null ? String(term.season).trim() : ''
  if (year && season) return `${year} · 第 ${season} 学期`
  if (year) return year
  if (season) return `第 ${season} 学期`
  return term.id
}

type ExtraPluginSettingsSection = PluginSettingsSection & {
  navKey: string
}

const extraPluginSections = computed<ExtraPluginSettingsSection[]>(() => {
  const existingIds = new Set(sections.value.map((item) => item.id))
  const existingPluginIds = new Set(
    sections.value.flatMap((section) => section.fields.map((field) => `${field.plugin_id}:${section.id}`)),
  )
  return pluginHost.settingsSections
    .filter(
      (section) =>
        !existingIds.has(section.id) &&
        !existingPluginIds.has(`${section.plugin_id}:${section.id}`),
    )
    .map((section) => ({
      ...section,
      navKey: `plugin-ext-${section.plugin_id}-${section.id}`,
    }))
})

const activeCategory = ref<string>(sections.value[0]?.id ?? '')
const pendingSection = ref<string>('')

function normalizeRequestedSection(): string {
  const querySection = route.query.section
  if (typeof querySection === 'string' && querySection.trim()) {
    return querySection.trim()
  }
  const hash = route.hash.replace(/^#/, '').trim()
  if (hash) {
    return hash.replace(/^setting-section-/, '')
  }
  return ''
}

function resolveCategoryId(target: string): string | null {
  if (!target) return null
  if (target === 'about' || target === 'migration') return target
  const matchedSection = sections.value.find((s) => s.id === target)
  if (matchedSection) return matchedSection.id
  const matchedExtra = extraPluginSections.value.find(
    (e) => e.navKey === target || e.id === target,
  )
  if (matchedExtra) return matchedExtra.navKey
  return null
}

function syncFallbackCategory() {
  if (pendingSection.value) {
    const resolved = resolveCategoryId(pendingSection.value)
    if (resolved) {
      activeCategory.value = resolved
      pendingSection.value = ''
      return
    }
  }
  if (activeCategory.value === 'about' || activeCategory.value === 'migration') return
  if (activeCategory.value && resolveCategoryId(activeCategory.value)) return
  if (sections.value.length > 0) {
    activeCategory.value = sections.value[0].id
  } else if (extraPluginSections.value.length > 0) {
    activeCategory.value = extraPluginSections.value[0].navKey
  } else if (!settingsStore.loading) {
    activeCategory.value = 'about'
  }
}

watch(
  () => [route.query.section, route.hash] as const,
  () => {
    const requested = normalizeRequestedSection()
    if (!requested) {
      syncFallbackCategory()
      return
    }
    const resolved = resolveCategoryId(requested)
    if (resolved) {
      activeCategory.value = resolved
      pendingSection.value = ''
    } else {
      pendingSection.value = requested
    }
  },
  { immediate: true },
)

watch(
  [sections, extraPluginSections, () => settingsStore.loading],
  () => {
    syncFallbackCategory()
  },
  { immediate: true },
)

function selectCategory(id: string) {
  activeCategory.value = id
  pendingSection.value = ''
  if (route.path === '/settings' && (route.query.section !== undefined || route.hash)) {
    void router.replace({ path: '/settings', query: { ...route.query, section: id } })
  }
}

const activeSection = computed<SettingsSectionSchema | undefined>(() =>
  sections.value.find((s) => s.id === activeCategory.value),
)

const activeExtraSection = computed<ExtraPluginSettingsSection | undefined>(() =>
  extraPluginSections.value.find((e) => e.navKey === activeCategory.value),
)

function formatExtraFieldValue(field: Record<string, unknown>): string {
  const name = typeof field.name === 'string' ? field.name : ''
  if (name && name in settingsStore.savedValues) {
    const val = settingsStore.savedValues[name]
    if (typeof val === 'boolean') return val ? '已开启' : '未开启'
    if (Array.isArray(val)) return val.length ? val.join(', ') : '空列表'
    if (val === null || val === undefined || val === '') return '—'
    return String(val)
  }
  if (field.default !== undefined && field.default !== null && field.default !== '') {
    return String(field.default)
  }
  return '由插件托管'
}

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
      secondary: '',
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
})

const traySaving = ref(false)
async function changeTray(event: Event) {
  const input = event.target as HTMLInputElement
  traySaving.value = true
  try {
    await runtime.setMinimizeToTray(input.checked)
  } catch {
    input.checked = runtime.trayBehavior.minimizeToTrayOnClose
    runtime.pushToast('无法更改关闭方式', 'error')
  } finally {
    traySaving.value = false
  }
}
</script>

<template>
  <div class="settings-page">
    <div v-if="settingsStore.loadError" class="inline-alert" role="alert">
      <span>加载设置项失败：{{ settingsStore.loadError }}</span>
      <button type="button" class="btn-ghost" @click="settingsStore.fetchSettings()">重试</button>
    </div>

    <div class="settings-layout">
      <nav class="settings-nav" aria-label="设置分类">
        <button
          v-for="section in sections"
          :key="section.id"
          type="button"
          class="settings-nav-item"
          :class="{ active: activeCategory === section.id }"
          :aria-current="activeCategory === section.id ? 'page' : undefined"
          @click="selectCategory(section.id)"
        >
          <span class="settings-nav-label">{{ sectionTitle(section) }}</span>
          <span
            v-if="(settingsStore.dirtyBySection[section.id] ?? 0) > 0"
            class="settings-nav-dirty-dot"
            aria-label="有未保存更改"
          />
        </button>

        <template v-if="extraPluginSections.length > 0">
          <div class="settings-nav-divider" role="separator" />
          <button
            v-for="extra in extraPluginSections"
            :key="extra.navKey"
            type="button"
            class="settings-nav-item"
            :class="{ active: activeCategory === extra.navKey }"
            :aria-current="activeCategory === extra.navKey ? 'page' : undefined"
            @click="selectCategory(extra.navKey)"
          >
            <span class="settings-nav-label">{{ extra.label }}</span>
          </button>
        </template>

        <div
          v-if="sections.length > 0 || extraPluginSections.length > 0"
          class="settings-nav-divider"
          role="separator"
        />

        <button
          type="button"
          class="settings-nav-item"
          :class="{ active: activeCategory === 'migration' }"
          :aria-current="activeCategory === 'migration' ? 'page' : undefined"
          @click="selectCategory('migration')"
        >
          <span class="settings-nav-label">导入旧版数据</span>
        </button>

        <button
          type="button"
          class="settings-nav-item"
          :class="{ active: activeCategory === 'about' }"
          :aria-current="activeCategory === 'about' ? 'page' : undefined"
          @click="selectCategory('about')"
        >
          <span class="settings-nav-label">关于</span>
        </button>
      </nav>

      <div class="settings-content">
        <!-- About Panel -->
        <section v-if="activeCategory === 'about'" class="settings-panel">
          <AboutView />
        </section>

        <!-- Migration Panel -->
        <section v-else-if="activeCategory === 'migration'" class="settings-panel">
          <MigrationCard />
        </section>

        <!-- Loading State -->
        <section
          v-else-if="settingsStore.loading && !activeSection && !activeExtraSection"
          class="settings-panel settings-state-panel"
        >
          <p class="settings-empty-note">正在加载设置…</p>
        </section>

        <!-- Active Settings Section -->
        <section
          v-else-if="activeSection"
          :id="`setting-section-${activeSection.id}`"
          class="settings-panel"
        >
          <div class="settings-panel-head">
            <h2 class="settings-panel-title">{{ sectionTitle(activeSection) }}</h2>
          </div>

          <!-- Appearance Built-in Controls -->
          <div v-if="activeSection.id === 'appearance'" class="settings-fields">
            <div class="setting-row is-boolean">
              <div class="setting-label-col">
                <span class="field-label">主题</span>
              </div>
              <div class="setting-control-col setting-control-end">
                <div class="segmented" role="group" aria-label="主题">
                  <button
                    type="button"
                    class="segmented-item"
                    :class="{ active: runtime.followSystem }"
                    @click="runtime.useSystemTheme()"
                  >
                    跟随系统
                  </button>
                  <button
                    type="button"
                    class="segmented-item"
                    :class="{ active: !runtime.followSystem && runtime.theme === 'light' }"
                    @click="runtime.setTheme('light')"
                  >
                    浅色
                  </button>
                  <button
                    type="button"
                    class="segmented-item"
                    :class="{ active: !runtime.followSystem && runtime.theme === 'dark' }"
                    @click="runtime.setTheme('dark')"
                  >
                    深色
                  </button>
                </div>
              </div>
            </div>

            <div class="setting-row is-boolean">
              <div class="setting-label-col">
                <label for="setting-minimize-to-tray" class="field-label">关闭窗口时留在后台</label>
              </div>
              <div class="setting-control-col setting-control-end">
                <label class="switch">
                  <input
                    id="setting-minimize-to-tray"
                    type="checkbox"
                    role="switch"
                    :checked="runtime.trayBehavior.minimizeToTrayOnClose"
                    :disabled="traySaving"
                    @change="changeTray"
                  >
                  <span class="switch-track" aria-hidden="true" />
                </label>
              </div>
            </div>
          </div>

          <!-- Storage Built-in Controls -->
          <template v-if="activeSection.id === 'storage'">
            <div v-if="isReadOnlySection(activeSection)" class="settings-metrics-strip">
              <div
                v-for="field in activeSection.fields"
                :key="field.name"
                class="settings-metric-item"
              >
                <span class="metric-label">{{ field.label }}</span>
                <strong class="readonly-metric-value">{{ formatReadOnlyValue(field).primary }}</strong>
                <span v-if="formatReadOnlyValue(field).secondary" class="readonly-metric-sub">
                  {{ formatReadOnlyValue(field).secondary }}
                </span>
              </div>
            </div>

            <div class="settings-fields">
              <div class="setting-row is-boolean">
                <div class="setting-label-col">
                  <span class="field-label">数据目录</span>
                </div>
                <div class="setting-control-col setting-control-end">
                  <button
                    type="button"
                    class="btn-subtle btn-compact"
                    @click="runtime.openManagedDir('data')"
                  >
                    打开数据目录
                  </button>
                </div>
              </div>

              <div
                v-if="activeSection.fields.some((f) => f.name === 'cache_file_count')"
                class="setting-row is-boolean"
              >
                <div class="setting-label-col">
                  <span class="field-label">课程与资源缓存</span>
                </div>
                <div class="setting-control-col setting-control-end">
                  <button
                    type="button"
                    class="btn-danger-outline btn-compact"
                    :disabled="clearing || settingsStore.saving || settingsStore.isDirty"
                    @click="clearCache"
                  >
                    {{ clearing ? '清除中…' : '清除缓存' }}
                  </button>
                </div>
              </div>

              <div class="setting-row is-boolean">
                <div class="setting-label-col">
                  <label for="setting-diagnostics" class="field-label">开发者诊断入口</label>
                </div>
                <div class="setting-control-col setting-control-end">
                  <label class="switch">
                    <input id="setting-diagnostics" v-model="diagnostics" type="checkbox" role="switch">
                    <span class="switch-track" aria-hidden="true" />
                  </label>
                </div>
              </div>
            </div>
          </template>

          <!-- Read-only Metrics Strip for non-storage read-only sections -->
          <div
            v-if="activeSection.id !== 'storage' && isReadOnlySection(activeSection)"
            class="settings-metrics-strip"
          >
            <div
              v-for="field in activeSection.fields"
              :key="field.name"
              class="settings-metric-item"
            >
              <span class="metric-label">{{ field.label }}</span>
              <strong class="readonly-metric-value">{{ formatReadOnlyValue(field).primary }}</strong>
              <span v-if="formatReadOnlyValue(field).secondary" class="readonly-metric-sub">
                {{ formatReadOnlyValue(field).secondary }}
              </span>
            </div>
          </div>

          <!-- Declarative Field List -->
          <div
            v-else-if="!isReadOnlySection(activeSection) && activeSection.fields.length"
            class="settings-fields"
          >
            <div
              v-for="field in activeSection.fields"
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
                      role="switch"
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
                    <span class="setting-inline-status" :class="{ 'is-configured': field.has_value }">
                      <span class="setting-status-dot" aria-hidden="true" />
                      {{ field.has_value ? '已配置' : '未配置' }}
                    </span>
                  </div>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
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

              <!-- Default Term Select -->
              <template v-else-if="field.name === 'default_term_id'">
                <div class="setting-label-col">
                  <label for="term-select" class="field-label">
                    默认学期
                    <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                  </label>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <select
                    id="term-select"
                    class="select-input"
                    :value="settingsStore.draftValues[field.name]"
                    :disabled="settingsStore.saving"
                    @change="settingsStore.setFieldValue(field.name, ($event.target as HTMLSelectElement).value)"
                  >
                    <option value="">当前学期</option>
                    <option value="__all__">全部学期</option>
                    <option
                      v-if="
                        settingsStore.draftValues[field.name] &&
                        settingsStore.draftValues[field.name] !== '__all__' &&
                        !terms.some((term) => term.id === settingsStore.draftValues[field.name])
                      "
                      :value="settingsStore.draftValues[field.name]"
                    >
                      {{ settingsStore.draftValues[field.name] }}
                    </option>
                    <option v-for="term in terms" :key="term.id" :value="term.id">
                      {{ formatTermLabel(term) }}
                    </option>
                  </select>
                </div>
              </template>

              <!-- ASR Model & Compute Type -->
              <template v-else-if="modelInfo && (field.name === 'asr_model' || field.name === 'asr_compute_type')">
                <div class="setting-label-col">
                  <label class="field-label" :for="field.name">
                    {{ field.label }}
                    <span v-if="settingsStore.isFieldDirty(field)" class="dirty-dot" title="已修改" />
                  </label>
                  <p v-if="field.description" class="field-hint">{{ field.description }}</p>
                </div>
                <div class="setting-control-col">
                  <div v-if="field.name === 'asr_model'" class="input-with-action">
                    <input
                      :id="field.name"
                      class="text-input"
                      :list="`${field.name}-options`"
                      :value="String(settingsStore.draftValues[field.name] ?? '')"
                      :disabled="settingsStore.saving"
                      @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).value)"
                    >
                    <button
                      type="button"
                      class="btn-subtle btn-compact"
                      @click="router.push('/plugin/transcription')"
                    >
                      管理模型
                    </button>
                  </div>
                  <input
                    v-else
                    :id="field.name"
                    class="text-input"
                    :list="`${field.name}-options`"
                    :value="String(settingsStore.draftValues[field.name] ?? '')"
                    :disabled="settingsStore.saving"
                    @input="settingsStore.setFieldValue(field.name, ($event.target as HTMLInputElement).value)"
                  >
                  <datalist v-if="field.name === 'asr_model'" :id="`${field.name}-options`">
                    <option v-for="m in modelInfo.models" :key="m.model" :value="m.model">
                      {{ asrModelOptionLabel(m) }}
                    </option>
                  </datalist>
                  <datalist v-else :id="`${field.name}-options`">
                    <option v-for="value in precisions" :key="value" :value="value" />
                  </datalist>
                  <p v-if="field.name === 'asr_compute_type' && !precisions.length" class="field-hint">
                    当前设备不可用，已保留原设置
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
                    <span v-if="numberRangeHint(field)" class="field-meta-text">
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
                    <span class="field-meta-text">当前 {{ lineCount(field.name) }} 项</span>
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

        <!-- Extra Declarative Plugin Settings Section -->
        <section
          v-else-if="activeExtraSection"
          :id="`setting-section-${activeExtraSection.navKey}`"
          class="settings-panel"
        >
          <div class="settings-panel-head">
            <div class="settings-panel-title-wrap">
              <h2 class="settings-panel-title">{{ activeExtraSection.label }}</h2>
              <code v-if="diagnostics" class="plugin-id">{{ activeExtraSection.plugin_id }}</code>
            </div>
            <button
              v-if="pluginHost.hasPage(activeExtraSection.plugin_id)"
              type="button"
              class="btn-subtle btn-compact"
              @click="router.push(`/plugin/${activeExtraSection.plugin_id}`)"
            >
              打开插件界面
            </button>
          </div>

          <p v-if="!activeExtraSection.fields || !activeExtraSection.fields.length" class="settings-empty-note">
            请在插件中设置。
          </p>

          <div v-else class="settings-fields">
            <div
              v-for="(field, idx) in activeExtraSection.fields"
              :key="`${activeExtraSection.navKey}-${String(field.name ?? idx)}`"
              class="setting-row"
            >
              <div class="setting-label-col">
                <div class="field-label-row">
                  <span class="field-label">{{ String(field.label || field.name || `字段 ${idx + 1}`) }}</span>
                  <code v-if="diagnostics && typeof field.name === 'string'" class="dep-req">{{ field.name }}</code>
                  <code v-if="diagnostics && typeof field.type === 'string'" class="dep-req">{{ field.type }}</code>
                </div>
                <p v-if="typeof field.description === 'string' && field.description" class="field-hint">
                  {{ field.description }}
                </p>
              </div>
              <div class="setting-control-col">
                <div class="readonly-inline-value">
                  <strong>{{ formatExtraFieldValue(field) }}</strong>
                </div>
              </div>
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
              共有 <strong>{{ settingsStore.dirtyCount }}</strong> 项未保存更改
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
