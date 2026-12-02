export interface OcrCacheStatus {
  enabled: boolean
  entries: number
  size_bytes: number
}

export interface OcrStatusResponse {
  engine: 'auto' | 'rapidocr' | 'tesseract' | 'ai' | string
  workers: number
  onnx_threads: number
  max_side: number
  use_angle_cls: boolean
  max_images: number
  rapidocr_available: boolean
  tesseract_available: boolean
  ai_available: boolean
  cache: OcrCacheStatus
}

export interface ClearOcrCacheResponse {
  ok: boolean
  deleted: number
}
