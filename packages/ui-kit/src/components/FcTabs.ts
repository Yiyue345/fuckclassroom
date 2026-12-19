import { defineComponent, h, ref, onMounted, onUpdated, onUnmounted, type PropType } from 'vue'
import type { FcTabItem, FcTabsVariant } from '../types.js'

export const FcTabs = defineComponent({
  name: 'FcTabs',
  props: {
    items: {
      type: Array as PropType<readonly FcTabItem[]>,
      required: true,
    },
    modelValue: {
      type: String,
      required: true,
    },
    variant: {
      type: String as PropType<FcTabsVariant>,
      default: 'underline',
    },
    ariaLabel: {
      type: String,
      default: '标签页切换',
    },
  },
  emits: {
    'update:modelValue': (_id: string) => true,
    change: (_id: string) => true,
  },
  setup(props, { emit, attrs }) {
    const buttonRefs = ref<Array<HTMLButtonElement | null>>([])

    const line = ref<HTMLElement>()
    let observer: ResizeObserver | undefined
    function align() {
      const tab = buttonRefs.value[props.items.findIndex(item => item.id === props.modelValue)]
      if (!line.value) return
      line.value.style.width = (tab?.offsetWidth ?? 0) + 'px'
      line.value.style.transform = 'translateX(' + (tab?.offsetLeft ?? 0) + 'px)'
    }
    function observeTabs() {
      observer?.disconnect()
      for (const tab of buttonRefs.value) if (tab) observer?.observe(tab)
      align()
    }
    onMounted(() => {
      if (typeof ResizeObserver !== 'undefined') observer = new ResizeObserver(align)
      observeTabs()
    })
    onUpdated(observeTabs)
    onUnmounted(() => observer?.disconnect())

    const selectTab = (item: FcTabItem) => {
      if (item.disabled || item.id === props.modelValue) return
      emit('update:modelValue', item.id)
      emit('change', item.id)
    }

    const focusAndSelect = (index: number) => {
      const target = props.items[index]
      if (!target || target.disabled) return
      buttonRefs.value[index]?.focus()
      selectTab(target)
    }

    const findEnabledIndex = (start: number, step: 1 | -1): number => {
      const len = props.items.length
      if (len === 0) return -1
      for (let offset = 1; offset <= len; offset += 1) {
        const candidate = (start + step * offset + len) % len
        if (!props.items[candidate]?.disabled) return candidate
      }
      return -1
    }

    const onKeydown = (event: KeyboardEvent, currentIndex: number) => {
      if (event.key === 'ArrowRight') {
        event.preventDefault()
        const next = findEnabledIndex(currentIndex, 1)
        if (next >= 0) focusAndSelect(next)
      } else if (event.key === 'ArrowLeft') {
        event.preventDefault()
        const prev = findEnabledIndex(currentIndex, -1)
        if (prev >= 0) focusAndSelect(prev)
      } else if (event.key === 'Home') {
        event.preventDefault()
        const first = props.items.findIndex((item) => !item.disabled)
        if (first >= 0) focusAndSelect(first)
      } else if (event.key === 'End') {
        event.preventDefault()
        for (let i = props.items.length - 1; i >= 0; i -= 1) {
          if (!props.items[i]?.disabled) {
            focusAndSelect(i)
            break
          }
        }
      }
    }

    return () =>
      h(
        'div',
        {
          ...attrs,
          role: 'tablist',
          'aria-label': props.ariaLabel,
          class: ['fc-tabs', `fc-tabs--${props.variant}`],
        },
        [...props.items.map((item, index) => {
          const active = item.id === props.modelValue
          return h(
            'button',
            {
              key: item.id,
              ref: (el) => {
                buttonRefs.value[index] = el as HTMLButtonElement | null
              },
              type: 'button',
              role: 'tab',
              id: `fc-tab-${item.id}`,
              'aria-selected': active ? 'true' : 'false',
              'aria-disabled': item.disabled ? 'true' : undefined,
              disabled: item.disabled,
              tabindex: active ? 0 : -1,
              class: ['fc-tabs__tab', active && 'fc-tabs__tab--active'],
              onClick: () => selectTab(item),
              onKeydown: (event: KeyboardEvent) => onKeydown(event, index),
            },
            [
              h('span', { class: 'fc-tabs__label' }, item.label),
              item.badge !== undefined && item.badge !== null && item.badge !== ''
                ? h('span', { class: 'fc-tabs__badge fc-tabular' }, String(item.badge))
                : null,
            ],
          )
        }), props.variant === 'underline' ? h('span', { ref: line, class: 'fc-tab-line', 'aria-hidden': true }) : null],
      )
  },
})
