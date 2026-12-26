import type { PluginConfig, ThemeConfig } from '@fuckclassroom/plugin-ui-sdk'

export type SidecarConfig = {
  baseUrl: string
  sessionToken: string
  sessionId: string
}

export type BootstrapPhase =
  | 'checking_runtime'
  | 'provisioning_env'
  | 'starting_sidecar'
  | 'ready'
  | 'failed'

export type BootstrapStatus = {
  phase: BootstrapPhase
  progress: number
  message: string
  detail: string | null
  runtimeMode: 'dev' | 'bundled' | string
  appRoot: string
  logsDir: string
  dataDir: string
  pythonExecutable: string | null
  uvPath: string | null
  sidecar: SidecarConfig | null
  error: string | null
}

export type TrayBehavior = {
  minimizeToTrayOnClose: boolean
}

export type ManagedDirKind = 'data' | 'logs' | 'plugins' | 'models'

export type HealthResponse = {
  ok: boolean
  session_id: string
  runtime_generation: number
  pid?: number
  uptime_seconds?: number
  mode?: string
}

export type RuntimeInfo = {
  app_version: string
  python_version: string
  python_executable: string
  installer_mode: string
  uv_path: string | null
  paths: {
    data_dir: string
    plugins_dir: string
    models_dir: string
    logs_dir: string
    uv_cache_dir: string
  }
  runtime_generation: number
  reloading: boolean
  last_reload_error: string
  plugins_summary: {
    total: number
    enabled: number
    external: number
  }
  tasks_summary: {
    running: number
    succeeded: number
    failed: number
    cancelled: number
  }
}

export type TaskLogEntry = {
  timestamp: string
  level: 'debug' | 'info' | 'warning' | 'error' | string
  message: string
}

export type TaskRecord = {
  id: string
  title: string
  status: 'running' | 'succeeded' | 'failed' | 'cancelled' | string
  progress: number
  message: string
  result_url: string | null
  error: string | null
  created_at: string
  updated_at: string
  auto_open_result?: boolean
  detail_progress?: number | null
  detail_message?: string | null
  cancel_requested?: boolean
  cancelled_at?: string | null
  notify_on_complete?: boolean
  logs: TaskLogEntry[]
}

export type DemoTaskOptions = {
  title?: string
  steps?: number
  step_delay_ms?: number
  should_fail?: boolean
  notify?: boolean
}

export type MicroSlot = { id: string; slot: string; label: string; rpc_method: 'tasks.demo' }
export type Bootstrap = {
  manifest: {
    id: string
    name: string
    version: string
    ui: { api_version: 1; micro_slots: MicroSlot[]; page: { entry: string } }
  }
  runtime_generation: number
  plugin_ui_url: string
  scoped_plugin_token: string
  view_id: string
}

export type MediaAsset = {
  url: string
  asset_id: 'demo-wav' | 'demo-hls'
  content_type: string
  expires_at: number
  duration: number
  size?: number
}

export type EventEnvelope = {
  schema_version: 1
  session_id: string
  sequence: number
  source: 'task_manager' | 'plugin_runtime' | 'host'
  runtime_generation: number
  type: string
  task_id: string | null
  timestamp: string
  payload: Record<string, unknown>
}

/* Phase 2: Plugins & Marketplace */

export type PluginDependencyStatus = {
  label: string
  requirement: string
  import_name: string
  installed: boolean
  version: string
  optional: boolean
  skipped: boolean
}

export type PluginStatusRow = {
  id: string
  name: string
  description: string
  version: string
  requires: string[]
  dependents: string[]
  missing_plugin_dependencies: string[]
  plugin_dependency_issue: boolean
  builtin: boolean
  source_label: string
  execution: string
  isolated: boolean
  route_prefix: string
  rpc_api_version: number
  rpc_permissions: string[]
  current_enabled: boolean
  desired_enabled: boolean
  restart_required: boolean
  sidecar_restart_required?: boolean
  locked: boolean
  dependencies: PluginDependencyStatus[]
  missing_required_dependencies: PluginDependencyStatus[]
  missing_optional_dependencies: PluginDependencyStatus[]
  dependency_issue: boolean
  compatible: boolean
  compatibility_state: string
  compatibility_label: string
  compatibility_severity: string
  compatibility_message: string
  plugin_api_compatible: boolean
  rpc_api_compatible: boolean
  app_version_satisfied: boolean
  api_version: number
  current_api_version: number
  current_rpc_api_version: number
  app_requires: string
  app_version: string
}

export type PluginReloadStatus = {
  reloading?: boolean
  last_error?: string
  [key: string]: unknown
}

export type PluginsOverview = {
  status_rows: PluginStatusRow[]
  selection_source: 'argument' | 'environment' | 'state' | 'default' | string
  mutable: boolean
  api_version: number
  app_version: string
  hot_reload_available: boolean
  reload_status: PluginReloadStatus
  restart_required: boolean
  sidecar_restart_required?: boolean
}

export type PluginEnabledResponse = PluginsOverview & {
  ok: boolean
  plugin_id: string
  desired_enabled: string[]
  reloading: boolean
}

export type PluginTaskStartResponse = {
  ok: boolean
  task: TaskRecord
  already_running: boolean
}

export type PluginDeleteResponse = {
  ok: boolean
  plugin_id: string
  reloading: boolean
  cleanup_warning: string | null
}

export type RegistryPluginRow = {
  id: string
  name: string
  summary: string
  publisher: string
  official: boolean
  status: string
  installed_version: string
  target_version: string
  action: 'install' | 'update' | 'installed' | 'unavailable' | string
  update_blocked: boolean
  compatibility_state: string
  compatibility_label: string
  compatibility_message: string
  compatibility_severity: 'info' | 'warning' | 'error' | string
  app_version_satisfied: boolean
  channel: string
  released_at: string
  changelog_url: string
  signed: boolean
  required_plugins: string[]
  missing_plugin_dependencies: string[]
  ui_support?: 'desktop' | 'headless_only' | 'web' | 'none' | string
}

export type RegistryCatalogResponse = {
  registry_url: string
  include_beta: boolean
  plugins: RegistryPluginRow[]
  install_tasks: Record<string, TaskRecord>
}

export type RegistryPreferencesResponse = {
  include_beta: boolean
}

/* Phase 2: Level 1 Declarative Settings */

export type SettingFieldType =
  | 'text'
  | 'password'
  | 'number'
  | 'select'
  | 'boolean'
  | 'string_list'
  | 'read_only'

export type SettingFieldSchema = {
  name: string
  label: string
  type: SettingFieldType | string
  description: string
  plugin_id: string
  options?: string[]
  min?: number
  max?: number
  secret?: boolean
  has_value?: boolean
  read_only?: boolean
}

export type SettingsSectionSchema = {
  id: string
  title: string
  description: string
  fields: SettingFieldSchema[]
}

export type SettingsSnapshot = {
  values: Record<string, unknown>
  schema: SettingsSectionSchema[]
}

export type SettingsSaveResponse = {
  values: Record<string, unknown>
  reloading: boolean
}

/* Phase 2: Accounts & Auth Challenge */

export type WebVpnState =
  | 'unknown'
  | 'authenticated'
  | 'expired'
  | 'login_required'
  | 'verification_required'
  | 'unreachable'
  | 'recovering'
  | 'failed'
  | 'logged_out'
  | string

export type WebVpnSessionStatus = {
  state: WebVpnState
  reason: string
  checked_at: string | null
  retry_after: number
}

export type ClassroomSessionStatus = {
  is_logged_in: boolean
  saved_at?: string | null
  message: string
}

export type SelectionSessionStatus = {
  is_saved: boolean
  is_valid: boolean
  saved_at?: string | null
  checked_at?: string | null
  message: string
}

export type AttendanceSessionStatus = {
  is_saved: boolean
  is_valid: boolean
  account?: string
  login_method?: string
  message: string
}

export type PluginSessionStatus = {
  state?: WebVpnState
  reason?: string
  is_logged_in?: boolean
  is_saved?: boolean
  is_valid?: boolean
  account?: string
  login_method?: string
  saved_at?: string | null
  checked_at?: string | null
  retry_after?: number
  message?: string
}

export type AuthChallenge = {
  id: string
  system: string
  status: 'waiting' | 'sending' | 'verifying' | 'cancelled' | string
  message: string
  mobile: string
  error: string
  code_time: number
  retry_after: number
}

export type AccountsSnapshot = {
  has_credentials: boolean
  can_clear_credentials: boolean
  username: string
  credential_status: string
  sessions: {
    classroom: ClassroomSessionStatus | null
    selection: SelectionSessionStatus | null
    webvpn: WebVpnSessionStatus
    plugins: Record<string, PluginSessionStatus | null>
  }
  active_challenge: AuthChallenge | null
}

export type CredentialsMutationResponse = {
  ok: boolean
  has_credentials: boolean
  can_clear_credentials: boolean
  username: string
  credential_status: string
}

export type AuthChallengeResponse = {
  challenge: AuthChallenge | null
}

/* Phase 3: Multi-Plugin UI Extensions, Child WebView Pool & Native Popup Menu */

export type PluginNavItem = {
  id: string
  label: string
  icon?: string
  route?: string
  plugin_id: string
}

export type PluginMicroSlot = {
  id: string
  slot: string
  label: string
  rpc_method: string
  icon?: string
  confirm?: string
  plugin_id: string
}

export type PluginPageInfo = {
  entry: string
  keep_alive: boolean
  media_capabilities?: string[]
  plugin_id: string
}

export type PluginSettingsSection = {
  id: string
  label: string
  fields?: Array<Record<string, unknown>>
  plugin_id: string
}

export type UiExtensionsResponse = {
  nav_items: PluginNavItem[]
  micro_slots: Record<string, PluginMicroSlot[]>
  pages: PluginPageInfo[]
  settings_sections: PluginSettingsSection[]
}

export type PluginViewSessionResponse = {
  plugin_id: string
  runtime_generation: number
  plugin_ui_url: string
  scoped_plugin_token: string
  view_id: string
  keep_alive: boolean
}

export type MicroSlotInvokeResponse = {
  ok: boolean
  plugin_id: string
  slot_id: string
  method: string
  result: unknown
}

export type PluginViewSnapshot = {
  pluginId: string
  label: string
  keepAlive: boolean
  visible: boolean
}

export type PluginViewPoolSnapshot = {
  maxCached: number
  activePluginId: string | null
  globalOverlayHidden: boolean
  views: PluginViewSnapshot[]
}

export type PluginViewBounds = {
  x: number
  y: number
  width: number
  height: number
}

export type PopupMenuItem = {
  id: string
  label: string
  enabled?: boolean
  checked?: boolean
  separator?: boolean
}

export type PopupMenuSelectedPayload = {
  id: string
}

/* Phase 5: Ed25519 In-App Updater */

export type UpdaterPhase =
  | 'idle'
  | 'checking'
  | 'available'
  | 'up_to_date'
  | 'downloading'
  | 'downloaded'
  | 'installing'
  | 'unconfigured'
  | 'error'

export type UpdaterStatus = {
  state: UpdaterPhase | string
  configured: boolean
  currentVersion: string
  availableVersion: string | null
  notes: string | null
  pubDate: string | null
  downloadedBytes: number
  totalBytes: number | null
  readyToInstall: boolean
  error: string | null
}

/* Phase 6: 0.2.0 -> 0.3.0 Lossless Data Migration */

export type MigrationReceiptState = 'in_progress' | 'complete' | 'rolling_back' | 'rolled_back'

export type MigrationReceiptSummary = {
  version: 1
  source_root: string
  target_root: string
  state: MigrationReceiptState
  file_count: number
  directory_count: number
}

export type MigrationStatusResponse = {
  has_receipt: boolean
  receipt_path: string
  receipt: MigrationReceiptSummary | null
  active_task: TaskRecord | null
  target_root: string
  paths: RuntimeInfo['paths']
}

export type MigrationPlanRequest = {
  source_dir: string
  overwrite?: boolean
}

export type MigrationAction = 'copy' | 'skip' | 'conflict' | 'overwrite'

export type MigrationFile = {
  source: string
  target: string
  size: number
  sha256: string
  action: MigrationAction
  previous_sha256: string | null
}

export type MigrationPluginNote = {
  path: string
  compatible: boolean
  detail: string
}

export type MigrationPlanResponse = {
  source_root: string
  target_root: string
  file_count: number
  directory_count: number
  total_bytes: number
  files: MigrationFile[]
  directories: string[]
  conflicts: MigrationFile[]
  plugin_notes: MigrationPluginNote[]
  skipped_legacy_plugins: MigrationPluginNote[]
  estimated_actions: Record<MigrationAction, number>
}

export type MigrationRunRequest = MigrationPlanRequest

export type MigrationRunResponse = {
  ok: true
  task: TaskRecord
  already_running: boolean
}

export type MigrationRollbackRequest = { receipt_path?: string | null } | null

export type MigrationRollbackResponse = {
  ok: true
  result: { rolled_back_files: number }
}

export const HELLO_PLUGIN = 'hello-desktop'
export const HELLO_API = `/api/v1/plugins/${HELLO_PLUGIN}`
export const HELLO_HOST_API = `/api/v1/host/plugins/${HELLO_PLUGIN}`

export class HttpError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message)
  }
}

export async function hostRequest<T>(config: SidecarConfig, path: string, init?: RequestInit): Promise<T> {
  const url = new URL(path, config.baseUrl)
  if (url.origin !== config.baseUrl) throw new Error('URL is outside the desktop Sidecar')
  const headers = new Headers(init?.headers)
  headers.set('Authorization', `Bearer ${config.sessionToken}`)
  if (init?.body && !(init.body instanceof Blob)) headers.set('Content-Type', 'application/json')
  const response = await fetch(url, {
    ...init,
    headers,
    cache: 'no-store',
    credentials: 'omit',
    redirect: 'error',
    signal: init?.signal ?? AbortSignal.timeout(6000),
  })
  if (!response.ok) {
    const data: { detail?: unknown } = await response.json().catch(() => ({}))
    const detail = typeof data.detail === 'string' ? data.detail : response.statusText
    throw new HttpError(response.status, `HTTP ${response.status} ${detail}`)
  }
  if (response.status === 204) return undefined as T
  return await response.json() as T
}

export function themeMessage(view: Bootstrap, theme: ThemeConfig): PluginConfig {
  return { ...theme, scopedToken: view.scoped_plugin_token }
}

export function isTimeoutError(error: unknown): boolean {
  if (error instanceof DOMException && (error.name === 'TimeoutError' || error.name === 'AbortError')) {
    return true
  }
  if (error instanceof Error) {
    if (error.name === 'TimeoutError' || error.name === 'AbortError') return true
    const msg = error.message.toLowerCase()
    if (msg.includes('signal timed out') || msg.includes('timed out')) return true
  }
  return false
}

export function errorText(error: unknown): string {
  if (isTimeoutError(error)) return '请求超时，请稍后重试'
  return error instanceof Error ? error.message : String(error)
}
