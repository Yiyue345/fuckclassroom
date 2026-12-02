// Event Protocol v1

export type EventSource = 'task_manager' | 'plugin_runtime' | 'host'

export interface EventEnvelope {
  schema_version: 1
  session_id: string
  sequence: number
  source: EventSource
  runtime_generation: number
  type: string
  task_id: string | null
  timestamp: string
  payload: Record<string, unknown>
}

export type BootstrapPhase =
  | 'checking_runtime'
  | 'provisioning_env'
  | 'starting_sidecar'
  | 'ready'
  | 'failed'

export interface BootstrapStatus {
  phase: BootstrapPhase
  progress: number
  message: string
  detail: string | null
  runtimeMode: string
  appRoot: string
  logsDir: string
  dataDir: string
  pythonExecutable: string | null
  uvPath: string | null
  sidecar: SidecarConfig | null
  error: string | null
}

export interface TaskEventPayload {
  title: string
  status: string
  progress: number
  message: string
  result_url: string | null
  error: string | null
  created_at: string
  updated_at: string
  auto_open_result: boolean
  detail_progress: number | null
  detail_message: string | null
  cancel_requested: boolean
  notify: boolean
}

export interface TaskLogPayload {
  title: string
  entry: TaskLogEntry
}

export interface RuntimeReloadedPayload {
  last_error: string
}

// Desktop API v1

export interface SidecarConfig {
  baseUrl: string
  sessionToken: string
  sessionId: string
}

export interface HealthResponse {
  ok: boolean
  session_id: string
  runtime_generation: number
  pid?: number
  uptime_seconds?: number
  mode?: string
}

export interface RuntimeInfo {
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

export type RuntimeInfoResponse = RuntimeInfo

export interface TaskLogEntry {
  timestamp: string
  level: string
  message: string
}

export interface TaskRecord {
  id: string
  title: string
  status: string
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

export interface TaskListResponse {
  tasks: TaskRecord[]
}

export interface TaskCancelResponse {
  ok: true
  task: TaskRecord
}

export interface RuntimeReloadResponse {
  ok: true
  runtime_generation: number
  reloading: true
}

export interface DemoTaskOptions {
  title?: string
  steps?: number
  step_delay_ms?: number
  should_fail?: boolean
  notify?: boolean
}

export type DemoTaskRequest = DemoTaskOptions | null

export interface TrayBehavior {
  minimizeToTrayOnClose: boolean
}

// Tauri commands and events

export const POPUP_MENU_SELECTED_EVENT = 'fc://popup-menu-selected'
export const UPDATER_STATUS_EVENT = 'fc://updater-status'

export interface PopupMenuItem {
  id: string
  label: string
  enabled?: boolean
  checked?: boolean | null
  separator?: boolean
}

export interface ShowNativePopupMenuRequest {
  items: PopupMenuItem[]
  x?: number | null
  y?: number | null
}

export interface PopupMenuSelectedEvent {
  id: string
}

export type PopupMenuSelection = PopupMenuSelectedEvent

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

export interface UpdaterStatus {
  state: UpdaterPhase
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

export interface InstallAppUpdateRequest {
  hasRunningTasks?: boolean | null
  force?: boolean | null
}

export interface PluginViewSnapshot {
  pluginId: string
  label: string
  keepAlive: boolean
  visible: boolean
}

export interface PluginViewPoolSnapshot {
  maxCached: number
  activePluginId: string | null
  globalOverlayHidden: boolean
  views: PluginViewSnapshot[]
}

export type CloseAllPluginWebviewsResponse = PluginViewPoolSnapshot

export interface OpenExternalUrlRequest {
  url: string
}

export interface OpenExternalUrlResponse {
  ok: true
}

// Desktop HTTP

export interface MigrationReceiptSummary {
  version: 1
  source_root: string
  target_root: string
  state: 'in_progress' | 'complete' | 'rolling_back' | 'rolled_back'
  file_count: number
  directory_count: number
}

export interface MigrationStatusResponse {
  has_receipt: boolean
  receipt_path: string
  receipt: MigrationReceiptSummary | null
  active_task: TaskRecord | null
  target_root: string
  paths: RuntimeInfo['paths']
}

export interface MigrationPlanRequest {
  source_dir: string
  overwrite?: boolean
}

export type MigrationAction = 'copy' | 'skip' | 'conflict' | 'overwrite'

export interface MigrationFile {
  source: string
  target: string
  size: number
  sha256: string
  action: MigrationAction
  previous_sha256: string | null
}

export interface MigrationPluginNote {
  path: string
  compatible: boolean
  detail: string
}

export interface MigrationPlanResponse {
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

export interface MigrationRunResponse {
  ok: true
  task: TaskRecord
  already_running: boolean
}

export type MigrationRollbackRequest = { receipt_path?: string | null } | null

export interface MigrationRollbackResponse {
  ok: true
  result: { rolled_back_files: number }
}

export type MediaRoot = 'downloads' | 'outputs' | 'cache'
export type MediaPurpose = 'video' | 'audio' | 'image' | 'download' | 'hls'

export interface MediaSignRequest {
  root: MediaRoot
  path: string
  purpose: MediaPurpose
  ttl_seconds?: number
}

export interface MediaSignResponse {
  url: string
  token: string
  expires_at: number
  purpose: MediaPurpose
  content_type: string
  size: number
}

export type PluginId = string

export interface PluginDependencyStatus {
  label: string
  requirement: string
  import_name: string
  installed: boolean
  version: string
  optional: boolean
  skipped: boolean
}

export interface PluginStatusRow {
  id: PluginId
  name: string
  description: string
  version: string
  requires: PluginId[]
  dependents: PluginId[]
  missing_plugin_dependencies: PluginId[]
  plugin_dependency_issue: boolean
  builtin: boolean
  source_label: string
  execution: 'in_process' | 'process'
  isolated: boolean
  route_prefix: string
  rpc_api_version: number
  rpc_permissions: string[]
  current_enabled: boolean
  desired_enabled: boolean
  restart_required: boolean
  sidecar_restart_required: boolean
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

export interface PluginsOverview {
  status_rows: PluginStatusRow[]
  selection_source: string
  mutable: boolean
  api_version: number
  app_version: string
  hot_reload_available: boolean
  reload_status: Record<string, unknown>
  restart_required: boolean
}

export type RegistryUiSupport = 'web' | 'desktop' | 'headless_only' | 'none'

export interface RegistryPluginRow {
  id: PluginId
  name: string
  summary: string
  publisher: string
  official: boolean
  status: string
  installed_version: string
  target_version: string
  action: 'install' | 'update' | 'installed' | 'blocked' | 'unavailable'
  update_blocked: boolean
  compatibility_state: string
  compatibility_label: string
  compatibility_message: string
  compatibility_severity: string
  app_version_satisfied: boolean
  channel: string
  released_at: string
  changelog_url: string
  signed: boolean
  required_plugins: PluginId[]
  missing_plugin_dependencies: PluginId[]
  ui_support: RegistryUiSupport
}

export interface RegistryCatalogResponse {
  registry_url: string
  include_beta: boolean
  plugins: RegistryPluginRow[]
  install_tasks: Record<string, TaskRecord>
}

export interface PluginViewSessionResponse {
  plugin_id: PluginId
  runtime_generation: number
  plugin_ui_url: string
  scoped_plugin_token: string
  view_id: string
  keep_alive: boolean
}

export interface PluginUiBridgeConfig {
  pluginId: PluginId
  runtimeGeneration: number
  theme: 'light' | 'dark'
  tokens: Record<string, string>
  scopedToken: string
}

export interface UiNavItem extends NavItemSpec {
  plugin_id: PluginId
}

export interface UiMicroSlot extends MicroSlotSpec {
  plugin_id: PluginId
}

export interface UiPluginPage extends PluginPageSpec {
  plugin_id: PluginId
  keep_alive: boolean
}

export interface UiSettingsSection extends SettingsSectionSpec {
  plugin_id: PluginId
}

export interface UiExtensionsResponse {
  nav_items: UiNavItem[]
  micro_slots: Record<string, UiMicroSlot[]>
  pages: UiPluginPage[]
  settings_sections: UiSettingsSection[]
}

export interface MicroSlotInvokeRequest {
  params?: Record<string, unknown>
}

export interface PluginRpcInvokeResponse {
  ok: true
  result: unknown
}

export interface MicroSlotInvokeResponse extends PluginRpcInvokeResponse {
  plugin_id: PluginId
  slot_id: string
  method: string
}

export interface PluginRpcInvokeRequest extends MicroSlotInvokeRequest {
  method: string
}

// Plugin UI API v1

export interface PluginUiManifest {
  id: string
  name: string
  version: string
  api_version: number
  ui: PluginUiSpec
  [field: string]: unknown
}

export interface PluginUiSpec {
  api_version: 1
  micro_slots?: MicroSlotSpec[]
  nav_items?: NavItemSpec[]
  settings_sections?: SettingsSectionSpec[]
  page?: PluginPageSpec
}

export interface MicroSlotSpec {
  id: string
  slot: string
  label: string
  rpc_method: string
  icon?: string
  confirm?: string
}

export interface NavItemSpec {
  id: string
  label: string
  icon?: string
  route?: string
}

export interface SettingsSectionSpec {
  id: string
  label: string
  fields?: Record<string, unknown>[]
}

export interface PluginPageSpec {
  entry: string
  keep_alive?: boolean
  media_capabilities?: string[]
}

export interface ThemeSyncMessage {
  protocol: 'fc.plugin-ui.v1'
  type: 'host.config'
  pluginId: string
  viewId: string
  config: {
    theme: 'light' | 'dark'
    tokens: Record<string, string>
    scopedToken: string
  }
}
