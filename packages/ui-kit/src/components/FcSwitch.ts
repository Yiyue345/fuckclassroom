import { defineComponent, h } from 'vue'

let switchUid = 0

export const FcSwitch = defineComponent({
  name: 'FcSwitch',
  props: {
    modelValue: {
      type: Boolean,
      default: false,
    },
    label: {
      type: String,
      default: undefined,
    },
    description: {
      type: String,
      default: undefined,
    },
    disabled: {
      type: Boolean,
      default: false,
    },
    id: {
      type: String,
      default: undefined,
    },
  },
  emits: {
    'update:modelValue': (_value: boolean) => true,
    change: (_value: boolean) => true,
  },
  setup(props, { emit, attrs }) {
    const uid = ++switchUid
    const labelId = `fc-switch-label-${uid}`
    const descId = `fc-switch-desc-${uid}`

    const toggle = () => {
      if (props.disabled) return
      const next = !props.modelValue
      emit('update:modelValue', next)
      emit('change', next)
    }

    return () =>
      h(
        'div',
        {
          ...attrs,
          class: [
            'fc-switch',
            props.modelValue && 'fc-switch--checked',
            props.disabled && 'fc-switch--disabled',
          ],
          onClick: toggle,
        },
        [
          h(
            'button',
            {
              id: props.id,
              type: 'button',
              role: 'switch',
              'aria-checked': props.modelValue ? 'true' : 'false',
              'aria-labelledby': props.label ? labelId : undefined,
              'aria-describedby': props.description ? descId : undefined,
              disabled: props.disabled,
              class: 'fc-switch__control',
              onClick: (event: MouseEvent) => {
                event.stopPropagation()
                toggle()
              },
            },
            [h('span', { class: 'fc-switch__thumb', 'aria-hidden': 'true' })],
          ),
          props.label || props.description
            ? h('span', { class: 'fc-switch__text' }, [
                props.label ? h('span', { id: labelId, class: 'fc-switch__label' }, props.label) : null,
                props.description
                  ? h('span', { id: descId, class: 'fc-switch__description' }, props.description)
                  : null,
              ])
            : null,
        ],
      )
  },
})
