import { defineComponent, h, type PropType } from 'vue'
import type { FcButtonSize, FcButtonVariant } from '../types.js'

export const FcButton = defineComponent({
  name: 'FcButton',
  props: {
    variant: {
      type: String as PropType<FcButtonVariant>,
      default: 'secondary',
    },
    size: {
      type: String as PropType<FcButtonSize>,
      default: 'md',
    },
    type: {
      type: String as PropType<'button' | 'submit' | 'reset'>,
      default: 'button',
    },
    loading: {
      type: Boolean,
      default: false,
    },
    disabled: {
      type: Boolean,
      default: false,
    },
    block: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    click: (_event: MouseEvent) => true,
  },
  setup(props, { slots, emit, attrs }) {
    const onClick = (event: MouseEvent) => {
      if (props.disabled || props.loading) {
        event.preventDefault()
        return
      }
      emit('click', event)
    }

    return () =>
      h(
        'button',
        {
          ...attrs,
          type: props.type,
          disabled: props.disabled || props.loading,
          'aria-busy': props.loading ? 'true' : undefined,
          class: [
            'fc-btn',
            `fc-btn--${props.variant}`,
            `fc-btn--${props.size}`,
            props.block && 'fc-btn--block',
            props.loading && 'fc-btn--loading',
          ],
          onClick,
        },
        [
          props.loading
            ? h('span', { class: 'fc-spinner', 'aria-hidden': 'true' })
            : slots.icon
              ? h('span', { class: 'fc-btn__icon', 'aria-hidden': 'true' }, slots.icon())
              : null,
          slots.default ? h('span', { class: 'fc-btn__label' }, slots.default()) : null,
          slots.trailing
            ? h('span', { class: 'fc-btn__icon', 'aria-hidden': 'true' }, slots.trailing())
            : null,
        ],
      )
  },
})
