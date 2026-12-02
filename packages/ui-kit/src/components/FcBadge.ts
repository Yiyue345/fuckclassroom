import { defineComponent, h, type PropType } from 'vue'
import type { FcBadgeSize, FcTone } from '../types.js'

export const FcBadge = defineComponent({
  name: 'FcBadge',
  props: {
    tone: {
      type: String as PropType<FcTone>,
      default: 'neutral',
    },
    dot: {
      type: Boolean,
      default: false,
    },
    pulse: {
      type: Boolean,
      default: false,
    },
    size: {
      type: String as PropType<FcBadgeSize>,
      default: 'md',
    },
  },
  setup(props, { slots, attrs }) {
    return () =>
      h(
        'span',
        {
          ...attrs,
          class: ['fc-badge', `fc-badge--${props.tone}`, `fc-badge--${props.size}`],
        },
        [
          props.dot
            ? h('span', {
                class: ['fc-badge__dot', props.pulse && 'fc-badge__dot--pulse'],
                'aria-hidden': 'true',
              })
            : null,
          slots.default ? slots.default() : null,
        ],
      )
  },
})
