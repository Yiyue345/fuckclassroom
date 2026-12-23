import { PluginApiError, type PluginUiClient, type SignedMedia } from '@fuckclassroom/plugin-ui-sdk'
import type {
  CourseDetailResponse,
  CoursesResponse,
  DeleteDownloadResponse,
  DownloadsResponse,
  LessonResourceItem,
  LiveLessonResponse,
  LogoutResponse,
  OverviewResponse,
  TaskActionResponse,
  TermsResponse,
} from '../types/classroom'

const CLASSROOM_API_PREFIX = '/api/v1/plugins/classroom/'

export function extractErrorMessage(error: unknown, fallback = '请求失败，请稍后重试'): string {
  if (error instanceof PluginApiError) {
    if (typeof error.detail === 'string' && error.detail.trim()) {
      return error.detail
    }
    if (error.detail && typeof error.detail === 'object' && 'message' in error.detail) {
      const msg = (error.detail as { message?: unknown }).message
      if (typeof msg === 'string' && msg.trim()) return msg
    }
    return `接口返回错误 (HTTP ${error.status})`
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message
  }
  return fallback
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const qs = search.toString()
  return qs ? `?${qs}` : ''
}

function jsonPost(body?: unknown): RequestInit {
  if (body === undefined) {
    return { method: 'POST' }
  }
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export function fetchTaskStatus(client: PluginUiClient) {
  return client.apiFetch<Pick<OverviewResponse,
    'session' | 'recent_tasks' | 'running_task_count' | 'completed_task_count'
  >>('session')
}

export async function fetchOverview(
  client: PluginUiClient,
  options: { termId?: string | null; refresh?: boolean } = {},
): Promise<OverviewResponse> {
  const query = buildQuery({
    term_id: options.termId ?? undefined,
    refresh: options.refresh ? 'true' : undefined,
  })
  return client.apiFetch<OverviewResponse>(`overview${query}`)
}

export async function fetchTerms(
  client: PluginUiClient,
  refresh = false,
): Promise<TermsResponse> {
  const query = buildQuery({ refresh: refresh ? 'true' : undefined })
  return client.apiFetch<TermsResponse>(`terms${query}`)
}

export async function fetchCourses(
  client: PluginUiClient,
  options: { termId?: string | null; page?: number; pageSize?: number; refresh?: boolean } = {},
): Promise<CoursesResponse> {
  const query = buildQuery({
    term_id: options.termId ?? undefined,
    page: options.page ?? 1,
    page_size: options.pageSize ?? 100,
    refresh: options.refresh ? 'true' : undefined,
  })
  return client.apiFetch<CoursesResponse>(`courses${query}`)
}

export async function fetchCourseDetail(
  client: PluginUiClient,
  courseId: string,
  refresh = false,
): Promise<CourseDetailResponse> {
  const query = buildQuery({ refresh: refresh ? 'true' : undefined })
  return client.apiFetch<CourseDetailResponse>(
    `courses/${encodeURIComponent(courseId)}${query}`,
  )
}

export async function fetchLiveLesson(
  client: PluginUiClient,
  courseId: string,
  lessonId: string,
  afterId = 0,
): Promise<LiveLessonResponse> {
  const query = buildQuery({ after_id: Math.max(0, afterId) })
  return client.apiFetch<LiveLessonResponse>(
    `courses/${encodeURIComponent(courseId)}/lessons/${encodeURIComponent(lessonId)}/live${query}`,
  )
}

export async function startLessonDownloadAll(
  client: PluginUiClient,
  courseId: string,
  lessonId: string,
): Promise<TaskActionResponse> {
  return client.apiFetch<TaskActionResponse>(
    `courses/${encodeURIComponent(courseId)}/lessons/${encodeURIComponent(lessonId)}/download`,
    jsonPost({ download_all: true }),
  )
}

export async function startLessonResourceDownload(
  client: PluginUiClient,
  courseId: string,
  lessonId: string,
  resource: Pick<LessonResourceItem, 'id' | 'kind'>,
): Promise<TaskActionResponse> {
  return client.apiFetch<TaskActionResponse>(
    `courses/${encodeURIComponent(courseId)}/lessons/${encodeURIComponent(lessonId)}/download`,
    jsonPost({
      resource_kind: resource.kind,
      resource_id: resource.id,
      download_all: false,
    }),
  )
}

export async function fetchDownloads(client: PluginUiClient): Promise<DownloadsResponse> {
  return client.apiFetch<DownloadsResponse>('downloads')
}

export async function deleteDownloadedFile(
  client: PluginUiClient,
  relativePath: string,
): Promise<DeleteDownloadResponse> {
  return client.apiFetch<DeleteDownloadResponse>(
    'downloads/delete',
    jsonPost({ relative_path: relativePath }),
  )
}

export async function triggerAuthLogin(client: PluginUiClient): Promise<TaskActionResponse> {
  return client.apiFetch<TaskActionResponse>('auth/login', jsonPost())
}

export async function triggerAuthVerify(client: PluginUiClient): Promise<TaskActionResponse> {
  return client.apiFetch<TaskActionResponse>('auth/verify', jsonPost())
}

export async function triggerAuthLogout(client: PluginUiClient): Promise<LogoutResponse> {
  return client.apiFetch<LogoutResponse>('auth/logout', jsonPost())
}

export async function signDownloadMedia(
  client: PluginUiClient,
  relativePath: string,
  purpose: 'video' | 'audio' | 'image' | 'download',
): Promise<SignedMedia> {
  return client.signMedia({
    root: 'downloads',
    path: relativePath,
    purpose,
  })
}

/**
 * Fetch a protected classroom API asset (such as a live PPT slide image)
 * using the scoped Authorization Bearer header — NEVER passing tokens in URL query strings.
 */
export async function fetchProtectedBlobUrl(
  client: PluginUiClient,
  apiPath: string,
  signal?: AbortSignal,
): Promise<string> {
  const token = client.getScopedToken()
  if (!token) {
    throw new Error('插件授权凭证暂不可用，请重新连接')
  }
  const resolved = new URL(apiPath, window.location.origin)
  if (
    resolved.origin !== window.location.origin
    || !resolved.pathname.startsWith(CLASSROOM_API_PREFIX)
  ) {
    throw new Error('拒绝加载非本插件作用域内的资源地址')
  }
  const response = await fetch(resolved.href, {
    headers: { Authorization: `Bearer ${token}` },
    credentials: 'omit',
    redirect: 'error',
    cache: 'no-store',
    signal,
  })
  if (!response.ok) {
    throw new Error(`资源加载失败 (HTTP ${response.status})`)
  }
  const blob = await response.blob()
  return URL.createObjectURL(blob)
}
