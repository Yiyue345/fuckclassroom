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
