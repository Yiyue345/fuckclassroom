import {
  computed,
  defineComponent,
  getCurrentInstance,
  h,
  ref,
  watch,
  type PropType,
  type StyleValue,
} from 'vue'
import type { FcSortDirection, FcTableColumn, FcTableSortChange } from '../types.js'
import { computeVirtualWindow } from '../utils/virtualScroll.js'
import { FcEmptyState } from './FcEmptyState.js'

type RowRecord = Record<string, unknown>

function toCssSize(value: string | number | undefined): string | undefined {
  if (value === undefined) return undefined
  return typeof value === 'number' ? `${value}px` : value
}

function parseViewportHeight(maxHeight: string | number): number {
  if (typeof maxHeight === 'number') return maxHeight
  const parsed = Number.parseFloat(maxHeight)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 520
}

export const FcDataTable = defineComponent({
  name: 'FcDataTable',
  props: {
    columns: {
      type: Array as PropType<readonly FcTableColumn<RowRecord>[]>,
      required: true,
    },
    rows: {
      type: Array as PropType<readonly RowRecord[]>,
      default: () => [],
    },
    rowKey: {
      type: [String, Function] as PropType<
        string | ((row: RowRecord, index: number) => string | number)
      >,
      default: 'id',
    },
    rowHeight: {
      type: Number,
      default: 44,
    },
    maxHeight: {
      type: [Number, String] as PropType<number | string>,
      default: 520,
    },
    virtual: {
      type: Boolean,
      default: true,
    },
    overscan: {
      type: Number,
      default: 6,
    },
    sortKey: {
      type: String,
      default: undefined,
    },
    sortDir: {
      type: String as PropType<FcSortDirection>,
      default: null,
    },
    loading: {
      type: Boolean,
      default: false,
    },
    emptyText: {
      type: String,
      default: '暂无数据',
    },
    striped: {
      type: Boolean,
      default: false,
    },
    hoverable: {
      type: Boolean,
      default: true,
    },
  },
  emits: {
    'sort-change': (_payload: FcTableSortChange) => true,
    'row-click': (_row: RowRecord, _index: number, _event: MouseEvent) => true,
    'row-contextmenu': (_row: RowRecord, _index: number, _event: MouseEvent) => true,
  },
  setup(props, { slots, emit, attrs }) {
    const scrollerRef = ref<HTMLDivElement | null>(null)
    const scrollTop = ref(0)

    const viewportHeight = computed(() => {
      const clientHeight = scrollerRef.value?.clientHeight
      if (clientHeight && clientHeight > 0) return clientHeight
      return parseViewportHeight(props.maxHeight)
    })

    const virtualWindow = computed(() => {
      if (!props.virtual) {
        const total = props.rows.length
        return {
          startIndex: 0,
          endIndex: total,
          offsetTop: 0,
          offsetBottom: 0,
          totalHeight: total * props.rowHeight,
          visibleCount: total,
        }
      }
      return computeVirtualWindow({
        totalCount: props.rows.length,
        rowHeight: props.rowHeight,
        viewportHeight: viewportHeight.value,
        scrollTop: scrollTop.value,
        overscan: props.overscan,
      })
    })

    const visibleRows = computed(() => {
      const { startIndex, endIndex } = virtualWindow.value
      const slice: Array<{ row: RowRecord; index: number }> = []
      for (let i = startIndex; i < endIndex; i += 1) {
        const row = props.rows[i]
        if (row !== undefined) {
          slice.push({ row, index: i })
        }
      }
      return slice
    })

    watch(
      () => props.rows.length,
      (total) => {
        const maxScroll = Math.max(0, total * props.rowHeight - viewportHeight.value)
        if (scrollTop.value > maxScroll) {
          scrollTop.value = maxScroll
          if (scrollerRef.value) {
            scrollerRef.value.scrollTop = maxScroll
          }
        }
      },
    )

    const onScroll = (event: Event) => {
      const target = event.target as HTMLDivElement
      scrollTop.value = target.scrollTop
    }

    const resolveRowKey = (row: RowRecord, index: number): string | number => {
      if (typeof props.rowKey === 'function') {
        return props.rowKey(row, index)
      }
      const keyVal = row[props.rowKey]
      if (typeof keyVal === 'string' || typeof keyVal === 'number') {
        return keyVal
      }
      return index
    }

    const toggleSort = (col: FcTableColumn<RowRecord>) => {
      if (!col.sortable) return
      let nextDir: FcSortDirection = 'asc'
      if (props.sortKey === col.key) {
        if (props.sortDir === 'asc') nextDir = 'desc'
        else if (props.sortDir === 'desc') nextDir = null
      }
      emit('sort-change', { key: col.key, dir: nextDir })
    }

    const getAriaSort = (col: FcTableColumn<RowRecord>): 'ascending' | 'descending' | 'none' | undefined => {
      if (!col.sortable) return undefined
      if (props.sortKey !== col.key || !props.sortDir) return 'none'
      return props.sortDir === 'asc' ? 'ascending' : 'descending'
    }

    const renderCellContent = (col: FcTableColumn<RowRecord>, row: RowRecord, index: number) => {
      const rawValue = row[col.key]
      const namedSlot = slots[`cell-${col.key}`]
      if (namedSlot) {
        return namedSlot({ row, column: col, value: rawValue, index })
      }
      if (slots.cell) {
        return slots.cell({ row, column: col, value: rawValue, index })
      }
      if (col.formatter) {
        return String(col.formatter(row, index))
      }
      return rawValue === undefined || rawValue === null ? '' : String(rawValue)
    }

    const instance = getCurrentInstance()

    return () => {
      const colCount = Math.max(1, props.columns.length)
      const win = virtualWindow.value
      const hasRowClick = Boolean(instance?.vnode.props?.onRowClick)
      const scrollerStyle: StyleValue = {
        maxHeight: toCssSize(props.maxHeight),
      }

      return h(
        'div',
        {
          ...attrs,
          class: 'fc-table-wrap',
          'data-virtual': props.virtual ? 'true' : 'false',
          'data-total-rows': String(props.rows.length),
          'data-rendered-rows': String(visibleRows.value.length),
        },
        [
          props.loading
            ? h('div', {
                class: 'fc-table__loading-bar',
                role: 'progressbar',
                'aria-label': '数据加载中',
              })
            : null,
          h(
            'div',
            {
              ref: scrollerRef,
              class: 'fc-table-scroller',
              style: scrollerStyle,
              onScroll,
            },
            [
              h(
                'table',
                {
                  class: [
                    'fc-table',
                    props.striped && 'fc-table--striped',
                    props.hoverable && 'fc-table--hoverable',
                  ],
                },
                [
                  h(
                    'colgroup',
                    props.columns.map((col) =>
                      h('col', {
                        key: col.key,
                        style: {
                          width: toCssSize(col.width),
                          minWidth: toCssSize(col.minWidth),
                        },
                      }),
                    ),
                  ),
                  h('thead', { class: 'fc-table__head' }, [
                    h(
                      'tr',
                      props.columns.map((col) => {
                        const headerSlot = slots[`header-${col.key}`]
                        const isSortedAsc = props.sortKey === col.key && props.sortDir === 'asc'
                        const isSortedDesc = props.sortKey === col.key && props.sortDir === 'desc'
                        const content = headerSlot ? headerSlot({ column: col }) : col.label

                        return h(
                          'th',
                          {
                            key: col.key,
                            scope: 'col',
                            'aria-sort': getAriaSort(col),
                            class: [
                              'fc-table__th',
                              col.align === 'center' && 'fc-table__th--center',
                              col.align === 'right' && 'fc-table__th--right',
                            ],
                          },
                          col.sortable
                            ? [
                                h(
                                  'button',
                                  {
                                    type: 'button',
                                    class: 'fc-table__sort-btn',
                                    onClick: () => toggleSort(col),
                                  },
                                  [
                                    h('span', content),
                                    h(
                                      'span',
                                      { class: 'fc-table__sort-indicator', 'aria-hidden': 'true' },
                                      [
                                        h('span', { class: isSortedAsc ? 'active' : undefined }, '▲'),
                                        h('span', { class: isSortedDesc ? 'active' : undefined }, '▼'),
                                      ],
                                    ),
                                  ],
                                ),
                              ]
                            : content,
                        )
                      }),
                    ),
                  ]),
                  h(
                    'tbody',
                    props.rows.length === 0
                      ? [
                          h('tr', [
                            h('td', { colspan: colCount, class: 'fc-table__empty-cell' }, [
                              slots.empty
                                ? slots.empty()
                                : h(FcEmptyState, {
                                    title: props.emptyText,
                                    compact: true,
                                  }),
                            ]),
                          ]),
                        ]
                      : [
                          win.offsetTop > 0
                            ? h(
                                'tr',
                                {
                                  key: '__fc_spacer_top',
                                  class: 'fc-table__spacer',
                                  'aria-hidden': 'true',
                                },
                                [
                                  h('td', {
                                    colspan: colCount,
                                    class: 'fc-table__spacer-cell',
                                    style: { height: `${win.offsetTop}px` },
                                  }),
                                ],
                              )
                            : null,
                          ...visibleRows.value.map(({ row, index }) =>
                            h(
                              'tr',
                              {
                                key: resolveRowKey(row, index),
                                class: [
                                  'fc-table__row',
                                  index % 2 === 1 && 'fc-table__row--odd',
                                  hasRowClick && 'fc-table__row--clickable',
                                ],
                                style: { height: `${props.rowHeight}px` },
                                onClick: (event: MouseEvent) => emit('row-click', row, index, event),
                                onContextmenu: (event: MouseEvent) =>
                                  emit('row-contextmenu', row, index, event),
                              },
                              props.columns.map((col) =>
                                h(
                                  'td',
                                  {
                                    key: col.key,
                                    class: [
                                      'fc-table__td',
                                      col.align === 'center' && 'fc-table__td--center',
                                      col.align === 'right' && 'fc-table__td--right',
                                      col.numeric && 'fc-table__td--numeric',
                                    ],
                                    style: { height: `${props.rowHeight}px` },
                                  },
                                  renderCellContent(col, row, index),
                                ),
                              ),
                            ),
                          ),
                          win.offsetBottom > 0
                            ? h(
                                'tr',
                                {
                                  key: '__fc_spacer_bottom',
                                  class: 'fc-table__spacer',
                                  'aria-hidden': 'true',
                                },
                                [
                                  h('td', {
                                    colspan: colCount,
                                    class: 'fc-table__spacer-cell',
                                    style: { height: `${win.offsetBottom}px` },
                                  }),
                                ],
                              )
                            : null,
                        ],
                  ),
                ],
              ),
            ],
          ),
        ],
      )
    }
  },
})
