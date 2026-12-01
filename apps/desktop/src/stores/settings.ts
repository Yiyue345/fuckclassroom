import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch } from 'vue'
import { errorText } from '../bridge'
import type {
  EventEnvelope,
  SettingFieldSchema,
  SettingsSaveResponse,
  SettingsSectionSchema,
  SettingsSnapshot,
} from '../bridge'
import { useRuntimeStore } from './runtime'

function parseStringList(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return raw.map((item) => String(item).trim()).filter(Boolean)
  }
  if (typeof raw === 'string') {
    return raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
  }
  return []
}

function isReadOnlyField(field: SettingFieldSchema): boolean {
  return Boolean(field.read_only || field.type === 'read_only')
}

export const useSettingsStore = defineStore('settings', () => {
  const runtime = useRuntimeStore()

  const schema = shallowRef<SettingsSectionSchema[]>([])
  const savedValues = ref<Record<string, unknown>>({})
  const draftValues = ref<Record<string, unknown>>({})
  const loading = ref(false)
  const saving = ref(false)
  const loadError = ref('')
  const saveError = ref('')
  const validationErrors = ref<Record<string, string>>({})

  let unsubscribe: (() => void) | undefined

  const allFields = computed<SettingFieldSchema[]>(() =>
    schema.value.flatMap((section) => section.fields),
  )

  function buildDraftFromSaved(
    sections: SettingsSectionSchema[],
    values: Record<string, unknown>,
  ): Record<string, unknown> {
    const next: Record<string, unknown> = {}
    for (const section of sections) {
      for (const field of section.fields) {
        const current = values[field.name]
        if (isReadOnlyField(field)) {
          next[field.name] = current
        } else if (field.secret || field.type === 'password') {
          next[field.name] = ''
        } else if (field.type === 'string_list') {
          next[field.name] = parseStringList(current).join('\n')
        } else if (field.type === 'boolean') {
          next[field.name] = Boolean(current)
        } else if (field.type === 'number') {
          next[field.name] = current ?? ''
        } else {
          next[field.name] = current == null ? '' : String(current)
        }
      }
    }
    return next
  }

  function isFieldDirty(field: SettingFieldSchema): boolean {
    if (isReadOnlyField(field)) return false
    const draft = draftValues.value[field.name]
    const saved = savedValues.value[field.name]

    if (field.secret || field.type === 'password') {
      return typeof draft === 'string' && draft.trim().length > 0
    }
    if (field.type === 'boolean') {
      return Boolean(draft) !== Boolean(saved)
    }
    if (field.type === 'number') {
      if (draft === '' || draft === null || draft === undefined) {
        return saved !== null && saved !== undefined && saved !== ''
      }
      return Number(draft) !== Number(saved)
    }
    if (field.type === 'string_list') {
      const a = parseStringList(draft)
      const b = parseStringList(saved)
      if (a.length !== b.length) return true
      return a.some((item, idx) => item !== b[idx])
    }
    return String(draft ?? '') !== String(saved ?? '')
  }

  const dirtyFields = computed<SettingFieldSchema[]>(() =>
    allFields.value.filter((field) => isFieldDirty(field)),
  )

  const dirtyCount = computed(() => dirtyFields.value.length)
  const isDirty = computed(() => dirtyCount.value > 0)

  const dirtyBySection = computed<Record<string, number>>(() => {
    const map: Record<string, number> = {}
    for (const section of schema.value) {
      map[section.id] = section.fields.filter((field) => isFieldDirty(field)).length
    }
    return map
  })

  function setFieldValue(name: string, value: unknown) {
    draftValues.value = {
      ...draftValues.value,
      [name]: value,
    }
    if (validationErrors.value[name]) {
      const next = { ...validationErrors.value }
      delete next[name]
      validationErrors.value = next
    }
    if (saveError.value) {
      saveError.value = ''
    }
  }

  function resetDraft() {
    draftValues.value = buildDraftFromSaved(schema.value, savedValues.value)
    validationErrors.value = {}
    saveError.value = ''
  }

  function validateDirtyFields(): { ok: boolean; payload: Record<string, unknown> } {
    const errors: Record<string, string> = {}
    const payload: Record<string, unknown> = {}

    for (const field of dirtyFields.value) {
      const raw = draftValues.value[field.name]

      if (field.secret || field.type === 'password') {
        const text = typeof raw === 'string' ? raw.trim() : ''
        if (text.length > 0) {
          payload[field.name] = text
        }
        continue
      }

      if (field.type === 'number') {
        const text = String(raw ?? '').trim()
        if (!text) {
          errors[field.name] = '请输入有效的整数值'
          continue
        }
        const parsed = Number(text)
        if (!Number.isFinite(parsed) || !Number.isInteger(parsed)) {
          errors[field.name] = '必须为整数'
          continue
        }
        if (typeof field.min === 'number' && parsed < field.min) {
          errors[field.name] = `不能小于 ${field.min}`
          continue
        }
        if (typeof field.max === 'number' && parsed > field.max) {
          errors[field.name] = `不能大于 ${field.max}`
          continue
        }
        payload[field.name] = parsed
        continue
      }

      if (field.type === 'boolean') {
        payload[field.name] = Boolean(raw)
        continue
      }

      if (field.type === 'select') {
        const val = String(raw ?? '')
        if (field.options?.length && !field.options.includes(val)) {
          errors[field.name] = '请选择列表中的有效选项'
          continue
        }
        payload[field.name] = val
        continue
      }

      if (field.type === 'string_list') {
        payload[field.name] = parseStringList(raw)
        continue
      }

      payload[field.name] = String(raw ?? '')
    }

    validationErrors.value = errors
    return {
      ok: Object.keys(errors).length === 0,
      payload,
    }
  }

  async function fetchSettings() {
    if (!runtime.ready || !runtime.isDesktopBackend) return
    loading.value = true
    loadError.value = ''
    try {
      const data = await runtime.request<SettingsSnapshot>('/api/v1/settings')
      schema.value = data.schema ?? []
      savedValues.value = data.values ?? {}
      draftValues.value = buildDraftFromSaved(schema.value, savedValues.value)
      validationErrors.value = {}
      saveError.value = ''
    } catch (error) {
      loadError.value = errorText(error)
    } finally {
      loading.value = false
    }
  }

  async function saveSettings(): Promise<boolean> {
    if (!runtime.ready || !runtime.isDesktopBackend || !isDirty.value) return false
    saveError.value = ''
    const { ok, payload } = validateDirtyFields()
    if (!ok) {
      saveError.value = '部分配置项未通过校验，请检查标红字段'
      runtime.pushToast(saveError.value, 'warning')
      return false
    }
    if (Object.keys(payload).length === 0) {
      return false
    }

    saving.value = true
    try {
      const res = await runtime.request<SettingsSaveResponse>('/api/v1/settings', {
        method: 'PUT',
        body: JSON.stringify({ values: payload }),
        signal: AbortSignal.timeout(20000),
      })
      await fetchSettings()
      runtime.pushToast(
        res.reloading ? '设置已保存，正在热重载相关插件…' : '设置已保存并生效',
        'success',
      )
      return true
    } catch (error) {
      saveError.value = errorText(error)
      runtime.pushToast(`保存设置失败：${saveError.value}`, 'error')
      return false
    } finally {
      saving.value = false
    }
  }

  function handleEnvelope(envelope: EventEnvelope, transport: string) {
    if (transport === 'Snapshot') return
    if (envelope.type === 'runtime.reloaded' && !isDirty.value && schema.value.length > 0) {
      void fetchSettings()
    }
  }

  function bind() {
    if (!unsubscribe) {
      unsubscribe = runtime.subscribeEvents((event, transport) => handleEnvelope(event, transport))
    }
    watch(
      () => [runtime.ready, runtime.isDesktopBackend] as const,
      ([isReady, isDesktop]) => {
        if (!isReady || !isDesktop) {
          schema.value = []
          savedValues.value = {}
          draftValues.value = {}
          validationErrors.value = {}
        }
      },
    )
  }

  bind()

  return {
    schema,
    savedValues,
    draftValues,
    loading,
    saving,
    loadError,
    saveError,
    validationErrors,
    dirtyFields,
    dirtyCount,
    isDirty,
    dirtyBySection,
    isFieldDirty,
    setFieldValue,
    resetDraft,
    fetchSettings,
    saveSettings,
  }
})
