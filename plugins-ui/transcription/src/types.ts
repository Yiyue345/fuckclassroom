export interface AsrModelStatus {
  model: string
  installed: boolean
  size_bytes: number
  size_label: string
  path: string
}

export interface ActiveDownloadTask {
  id: string
  model: string
  status: string
  progress: number
}

export interface TranscriptionStatusResponse {
  model: string
  device: string
  compute_type: string
  cpu_available: boolean
  cuda_available: boolean
  cuda_reason: string
  cuda_device_count: number
  auto_device: string
  ctranslate2_version: string
  compute_types: {
    cpu: string[]
    cuda: string[]
  }
  models: AsrModelStatus[]
  installed_models: string[]
  model_status_error: string
  active_download_tasks: ActiveDownloadTask[]
}

export interface TaskSnapshot {
  id: string
  title: string
  status: string
  progress: number
  message?: string
}

export interface DownloadModelResponse {
  ok: boolean
  task: TaskSnapshot
}

export interface DeleteModelResponse {
  ok: boolean
  deleted: boolean
  model?: string
  path?: string
}
