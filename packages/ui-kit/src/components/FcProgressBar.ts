import { computed, defineComponent, h, type PropType } from 'vue'
import type { FcProgressTone } from '../types.js'

export const FcProgressBar = defineComponent({
  name: 'FcProgressBar',
  props: {
    value: {
      type: Number,
      default: 0,
    },
    indeterminate: {
      type: Boolean,
      default: false,
    },
    tone: {
      type: String as PropType<FcProgressTone>,
      default: 'primary',
    },
    label: {
      type: String,
      default: undefined,
    },
    showPercent: {
      type: Boolean,
      default: false,
    },
    size: {
      type: String as PropType<'sm' | 'md'>,
      default: 'md',
    },
  },
  setup(props, { attrs }) {
    const clamped = computed(() => {
      if (!Number.isFinite(props.value)) return 0
      return Math.min(100, Math.max(0, props.value))
    })

    const roundedPercent = computed(() => Math.round(clamped.value))

    return () => {
      const showMeta = Boolean(props.label || (props.showPercent && !props.indeterminate))

      return h(
        'div',
        {
          ...attrs,
          class: ['fc-progress', `fc-progress--${props.tone}`, `fc-progress--${props.size}`],
        },
        [
          showMeta
            ? h('div', { class: 'fc-progress__meta' }, [
                props.label ? h('span', { class: 'fc-progress__label' }, props.label) : h('span'),
                props.showPercent && !props.indeterminate
                  ? h('span', { class: 'fc-progress__percent fc-tabular' }, `${roundedPercent.value}%`)
                  : null,
              ])
            : null,
          h(
            'div',
            {
              class: 'fc-progress__track',
              role: 'progressbar',
              'aria-valuemin': 0,
              'aria-valuemax': 100,
              'aria-valuenow': props.indeterminate ? undefined : roundedPercent.value,
              'aria-label': props.label ?? '进度',
            },
            [
              h('div', {
                class: [
                  'fc-progress__fill',
                  props.indeterminate && 'fc-progress__fill--indeterminate',
                ],
                style: props.indeterminate ? undefined : { width: `${clamped.value}%` },
              }),
            ],
          ),
        ],
      )
    }
  },
})
