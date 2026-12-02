import { defineComponent, h, onBeforeUnmount, ref, watch } from 'vue'

export const FcSearchInput = defineComponent({
  name: 'FcSearchInput',
  props: {
    modelValue: {
      type: String,
      default: '',
    },
    placeholder: {
      type: String,
      default: '搜索...',
    },
    debounce: {
      type: Number,
      default: 0,
    },
    loading: {
      type: Boolean,
      default: false,
    },
    disabled: {
      type: Boolean,
      default: false,
    },
    clearable: {
      type: Boolean,
      default: true,
    },
    ariaLabel: {
      type: String,
      default: '搜索',
    },
  },
  emits: {
    'update:modelValue': (_value: string) => true,
    search: (_value: string) => true,
    clear: () => true,
  },
  setup(props, { emit, attrs }) {
    const inputRef = ref<HTMLInputElement | null>(null)
    const internalValue = ref(props.modelValue)
    let timer: ReturnType<typeof setTimeout> | undefined

    const clearPending = () => {
      if (timer !== undefined) {
        clearTimeout(timer)
        timer = undefined
      }
    }

    watch(
      () => props.modelValue,
      (next) => {
        if (next !== internalValue.value) {
          internalValue.value = next
        }
      },
    )

    onBeforeUnmount(clearPending)

    const commitValue = (value: string, immediate = false) => {
      clearPending()
      if (immediate || props.debounce <= 0) {
        emit('update:modelValue', value)
        emit('search', value)
        return
      }
      timer = setTimeout(() => {
        timer = undefined
        emit('update:modelValue', value)
        emit('search', value)
      }, props.debounce)
    }

    const onInput = (event: Event) => {
      const value = (event.target as HTMLInputElement).value
      internalValue.value = value
      commitValue(value, false)
    }

    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === 'Enter') {
        commitValue(internalValue.value, true)
      } else if (event.key === 'Escape' && internalValue.value && props.clearable) {
        onClear()
      }
    }

    const onClear = () => {
      if (props.disabled) return
      internalValue.value = ''
      commitValue('', true)
      emit('clear')
      inputRef.value?.focus()
    }

    return () =>
      h('div', { ...attrs, class: 'fc-search' }, [
        h(
          'span',
          { class: 'fc-search__icon', 'aria-hidden': 'true' },
          props.loading
            ? [h('span', { class: 'fc-spinner' })]
            : [
                h(
                  'svg',
                  {
                    width: 15,
                    height: 15,
                    viewBox: '0 0 16 16',
                    fill: 'none',
                    stroke: 'currentColor',
                    'stroke-width': 1.7,
                    'stroke-linecap': 'round',
                    'stroke-linejoin': 'round',
                  },
                  [h('circle', { cx: 7.2, cy: 7.2, r: 4.8 }), h('path', { d: 'M10.9 10.9L14 14' })],
                ),
              ],
        ),
        h('input', {
          ref: inputRef,
          type: 'search',
          value: internalValue.value,
          placeholder: props.placeholder,
          disabled: props.disabled,
          'aria-label': props.ariaLabel,
          'aria-busy': props.loading ? 'true' : undefined,
          class: 'fc-search__input',
          onInput,
          onKeydown,
        }),
        props.clearable && !props.disabled && internalValue.value.length > 0
          ? h(
              'button',
              {
                type: 'button',
                class: 'fc-search__clear',
                'aria-label': '清空搜索',
                onClick: onClear,
              },
              [
                h(
                  'svg',
                  {
                    width: 13,
                    height: 13,
                    viewBox: '0 0 14 14',
                    fill: 'none',
                    stroke: 'currentColor',
                    'stroke-width': 1.8,
                    'stroke-linecap': 'round',
                    'aria-hidden': 'true',
                  },
                  [h('path', { d: 'M3.5 3.5l7 7M10.5 3.5l-7 7' })],
                ),
              ],
            )
          : null,
      ])
  },
})
