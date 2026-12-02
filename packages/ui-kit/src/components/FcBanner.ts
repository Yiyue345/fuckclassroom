import { defineComponent, h, type PropType } from 'vue'
import type { FcBannerTone } from '../types.js'

function renderToneIcon(tone: FcBannerTone) {
  const baseProps = {
    width: 16,
    height: 16,
    viewBox: '0 0 16 16',
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': 1.7,
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
    'aria-hidden': 'true',
  }

  if (tone === 'success') {
    return h('svg', baseProps, [
      h('circle', { cx: 8, cy: 8, r: 6.2 }),
      h('path', { d: 'M5.4 8.2l1.8 1.8 3.4-3.7' }),
    ])
  }
  if (tone === 'warning') {
    return h('svg', baseProps, [
      h('path', { d: 'M8 2.2L14.2 13H1.8L8 2.2z' }),
      h('path', { d: 'M8 6.2v3.1' }),
      h('circle', { cx: 8, cy: 11.3, r: 0.6, fill: 'currentColor', stroke: 'none' }),
    ])
  }
  if (tone === 'danger') {
    return h('svg', baseProps, [
      h('circle', { cx: 8, cy: 8, r: 6.2 }),
      h('path', { d: 'M5.7 5.7l4.6 4.6M10.3 5.7l-4.6 4.6' }),
    ])
  }
  return h('svg', baseProps, [
    h('circle', { cx: 8, cy: 8, r: 6.2 }),
    h('path', { d: 'M8 7.4v3.4' }),
    h('circle', { cx: 8, cy: 5.2, r: 0.7, fill: 'currentColor', stroke: 'none' }),
  ])
}

export const FcBanner = defineComponent({
  name: 'FcBanner',
  props: {
    tone: {
      type: String as PropType<FcBannerTone>,
      default: 'info',
    },
    title: {
      type: String,
      default: undefined,
    },
    dismissible: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    dismiss: () => true,
  },
  setup(props, { slots, emit, attrs }) {
    return () => {
      const role = props.tone === 'danger' || props.tone === 'warning' ? 'alert' : 'status'

      return h(
        'div',
        {
          ...attrs,
          role,
          class: ['fc-banner', `fc-banner--${props.tone}`],
        },
        [
          h(
            'span',
            { class: 'fc-banner__icon', 'aria-hidden': 'true' },
            slots.icon ? slots.icon() : [renderToneIcon(props.tone)],
          ),
          h('div', { class: 'fc-banner__content' }, [
            props.title ? h('div', { class: 'fc-banner__title' }, props.title) : null,
            slots.default ? h('div', { class: 'fc-banner__body' }, slots.default()) : null,
          ]),
          slots.action || props.dismissible
            ? h('div', { class: 'fc-banner__controls' }, [
                slots.action ? slots.action() : null,
                props.dismissible
                  ? h(
                      'button',
                      {
                        type: 'button',
                        class: 'fc-banner__dismiss',
                        'aria-label': '关闭提示',
                        onClick: () => emit('dismiss'),
                      },
                      [
                        h(
                          'svg',
                          {
                            width: 14,
                            height: 14,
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
            : null,
        ],
      )
    }
  },
})
