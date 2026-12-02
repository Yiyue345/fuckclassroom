import { defineComponent, h } from 'vue'

function renderDefaultEmptyIcon() {
  return h(
    'svg',
    {
      width: 22,
      height: 22,
      viewBox: '0 0 24 24',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': 1.7,
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
      'aria-hidden': 'true',
    },
    [
      h('path', { d: 'M3 7.5A2.5 2.5 0 0 1 5.5 5h13A2.5 2.5 0 0 1 21 7.5v9a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5v-9Z' }),
      h('path', { d: 'M3 13h5.2l1.6 2h4.4l1.6-2H21' }),
    ],
  )
}

export const FcEmptyState = defineComponent({
  name: 'FcEmptyState',
  props: {
    title: {
      type: String,
      required: true,
    },
    description: {
      type: String,
      default: undefined,
    },
    compact: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { slots, attrs }) {
    return () =>
      h(
        'div',
        {
          ...attrs,
          class: ['fc-empty', props.compact && 'fc-empty--compact'],
        },
        [
          h(
            'div',
            { class: 'fc-empty__icon', 'aria-hidden': 'true' },
            slots.icon ? slots.icon() : [renderDefaultEmptyIcon()],
          ),
          h('h4', { class: 'fc-empty__title' }, props.title),
          props.description
            ? h('p', { class: 'fc-empty__description' }, props.description)
            : null,
          slots.default ? h('div', { class: 'fc-empty__description' }, slots.default()) : null,
          slots.action ? h('div', { class: 'fc-empty__action' }, slots.action()) : null,
        ],
      )
  },
})
