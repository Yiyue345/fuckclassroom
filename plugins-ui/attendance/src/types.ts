export interface KetangpaiSessionStatus {
  account: string
  is_saved: boolean
  is_valid: boolean | null
  login_method: 'password' | 'sms' | ''
  checked_at: string | null
  message: string
}

export interface QrScannerStatus {
  available: boolean
  engine: string | null
  initialized: boolean
  message: string
}

export interface AttendanceStatusResponse {
  ketangpai: KetangpaiSessionStatus
  qr: QrScannerStatus
}

export interface KetangpaiSessionMutationResponse {
  ok: boolean
  status: KetangpaiSessionStatus
}

export interface SmsStartResponse {
  ok: boolean
  session_id: string
  captcha_url: string
}

export interface SmsSendResponse {
  ok: boolean
  message: string
}

export interface QrMatchSignResult {
  attempted: boolean
  success: boolean
  state: string
  retryable: boolean
  message: string
}

export interface QrMatchItem {
  platform: string
  sign?: QrMatchSignResult
}

export interface QrScanResponse {
  slide_id: number
  created_at: string | null
  matches: QrMatchItem[]
  count: number
}
