import type { CourseDetailResponse } from '../types/classroom'

export function createCourseDetailLoader(
  fetchDetail: (id: string, refresh: boolean) => Promise<CourseDetailResponse>,
  display: (detail: CourseDetailResponse) => void,
  fail: (error: unknown) => void,
  setLoading: (loading: boolean) => void,
) {
  let sequence = 0
  return {
    cancel() {
      ++sequence
      setLoading(false)
    },
    async load(id: string, refresh: boolean) {
      const request = ++sequence
      setLoading(true)
      try {
        const detail = await fetchDetail(id, refresh)
        if (request !== sequence) return
        display(detail)
        // Older plugin hosts don't report cache age. Revalidate once in that case.
        if (!refresh && detail.needs_refresh !== false) {
          const fresh = await fetchDetail(id, true)
          if (request === sequence) display(fresh)
        }
      } catch (error) {
        if (request === sequence) fail(error)
      } finally {
        if (request === sequence) setLoading(false)
      }
    },
  }
}
