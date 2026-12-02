import { defineComponent, h } from 'vue'

export const FcCard = defineComponent({
  name: 'FcCard',
  props: {
    title: {
      type: String,
      default: undefined,
    },
    subtitle: {
      type: String,
      default: undefined,
    },
    padded: {
      type: Boolean,
      default: true,
    },
    hoverable: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { slots, attrs }) {
    return () => {
      const hasHeader = Boolean(props.title || props.subtitle || slots.header || slots.actions)

      return h(
        'section',
        {
          ...attrs,
          class: [
            'fc-card',
            props.padded && 'fc-card--padded',
            props.hoverable && 'fc-card--hoverable',
          ],
        },
        [
          hasHeader
            ? h('header', { class: 'fc-card__header' }, [
                h('div', { class: 'fc-card__heading' }, [
                  slots.header
                    ? slots.header()
                    : [
                        props.title ? h('h3', { class: 'fc-card__title' }, props.title) : null,
                        props.subtitle
                          ? h('p', { class: 'fc-card__subtitle' }, props.subtitle)
                          : null,
                      ],
                ]),
                slots.actions ? h('div', { class: 'fc-card__actions' }, slots.actions()) : null,
              ])
            : null,
          h('div', { class: 'fc-card__body' }, slots.default ? slots.default() : undefined),
          slots.footer ? h('footer', { class: 'fc-card__footer' }, slots.footer()) : null,
        ],
      )
    }
  },
})
