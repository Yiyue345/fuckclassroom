export interface VirtualWindowInput {
  totalCount: number
  rowHeight: number
  viewportHeight: number
  scrollTop: number
  overscan?: number
}

export interface VirtualWindow {
  startIndex: number
  endIndex: number
  offsetTop: number
  offsetBottom: number
  totalHeight: number
  visibleCount: number
}

/**
 * Pure virtual-scroll window calculator designed for 5,000+ table rows.
 * Keeps rendered row count bounded to visible viewport rows + 2 * overscan.
 */
export function computeVirtualWindow(input: VirtualWindowInput): VirtualWindow {
  const totalCount = Math.max(0, Math.floor(Number.isFinite(input.totalCount) ? input.totalCount : 0))
  const rowHeight = Math.max(1, Number.isFinite(input.rowHeight) ? input.rowHeight : 44)
  const viewportHeight = Math.max(0, Number.isFinite(input.viewportHeight) ? input.viewportHeight : 520)
  const overscan = Math.max(0, Math.floor(Number.isFinite(input.overscan ?? 6) ? (input.overscan ?? 6) : 6))

  if (totalCount === 0) {
    return {
      startIndex: 0,
      endIndex: 0,
      offsetTop: 0,
      offsetBottom: 0,
      totalHeight: 0,
      visibleCount: 0,
    }
  }

  const totalHeight = totalCount * rowHeight
  const maxScrollTop = Math.max(0, totalHeight - viewportHeight)
  const rawScrollTop = Number.isFinite(input.scrollTop) ? input.scrollTop : 0
  const clampedScrollTop = Math.min(Math.max(0, rawScrollTop), maxScrollTop)

  const firstVisible = Math.floor(clampedScrollTop / rowHeight)
  const lastVisibleExclusive = Math.ceil((clampedScrollTop + viewportHeight) / rowHeight)

  const startIndex = Math.max(0, firstVisible - overscan)
  const endIndex = Math.min(totalCount, Math.max(startIndex + 1, lastVisibleExclusive + overscan))

  const offsetTop = startIndex * rowHeight
  const offsetBottom = Math.max(0, (totalCount - endIndex) * rowHeight)

  return {
    startIndex,
    endIndex,
    offsetTop,
    offsetBottom,
    totalHeight,
    visibleCount: endIndex - startIndex,
  }
}
