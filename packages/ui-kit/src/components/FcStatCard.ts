import { defineComponent, h, type PropType } from 'vue'
import type { FcTone } from '../types.js'

export const FcStatCard = defineComponent({
  name: 'FcStatCard',
  props: {
    label: {
      type: String,
      required: true,
    },
    value: {
      type: [String, Number] as PropType<string | number>,
      required: true,
    },
    hint: {
      type: String,
      default: undefined,
    },
    tone: {
      type: String as PropType<FcTone>,
      default: 'neutral',
    },
    clickable: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { slots, attrs }) {
    return () =>
      h(
        'article',
        {
          ...attrs,
          class: [
            'fc-stat-card',
            `fc-stat-card--${props.tone}`,
            props.clickable && 'fc-stat-card--clickable',
          ],
        },
        [
          h('div', { class: 'fc-stat-card__top' }, [
            h('span', { class: 'fc-stat-card__label' }, props.label),
            slots.badge
              ? slots.badge()
              : slots.icon
                ? h('span', { class: 'fc-stat-card__icon', 'aria-hidden': 'true' }, slots.icon())
                : null,
          ]),
          h('div', { class: ['fc-stat-card__value', 'fc-tabular'] }, String(props.value)),
          props.hint ? h('div', { class: 'fc-stat-card__hint' }, props.hint) : null,
          slots.footer ? h('div', { class: 'fc-stat-card__footer' }, slots.footer()) : null,
        ],
      )
  },
})
