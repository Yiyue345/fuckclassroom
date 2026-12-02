import {
  Teleport,
  computed,
  defineComponent,
  h,
  onBeforeUnmount,
  watch,
  type PropType,
} from 'vue'

let modalUid = 0

export const FcModal = defineComponent({
  name: 'FcModal',
  props: {
    open: {
      type: Boolean,
      default: false,
    },
    title: {
      type: String,
      default: undefined,
    },
    subtitle: {
      type: String,
      default: undefined,
    },
    width: {
      type: [String, Number] as PropType<string | number>,
      default: 520,
    },
    closable: {
      type: Boolean,
      default: true,
    },
    closeOnBackdrop: {
      type: Boolean,
      default: true,
    },
    closeOnEsc: {
      type: Boolean,
      default: true,
    },
    teleportTo: {
      type: [String, Boolean] as PropType<string | false>,
      default: 'body',
    },
  },
  emits: {
    'update:open': (_open: boolean) => true,
    close: () => true,
  },
  setup(props, { slots, emit, attrs }) {
    const uid = ++modalUid
    const titleId = `fc-modal-title-${uid}`
    const subtitleId = `fc-modal-subtitle-${uid}`

    const maxWidthStyle = computed(() =>
      typeof props.width === 'number' ? `${props.width}px` : props.width,
    )

    const requestClose = () => {
      emit('update:open', false)
      emit('close')
    }

    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && props.open && props.closeOnEsc) {
        event.preventDefault()
        requestClose()
      }
    }

    const detachKeyListener = () => {
      if (typeof window !== 'undefined') {
        window.removeEventListener('keydown', onKeydown)
      }
    }

    watch(
      () => props.open,
      (isOpen) => {
        if (typeof window === 'undefined') return
        if (isOpen) {
          window.addEventListener('keydown', onKeydown)
        } else {
          detachKeyListener()
        }
      },
      { immediate: true },
    )

    onBeforeUnmount(detachKeyListener)

    const renderDialog = () => {
      if (!props.open) return null
      const hasHeader = Boolean(props.title || props.subtitle || slots.header || props.closable)

      return h(
        'div',
        {
          class: 'fc-modal-backdrop',
          onClick: (event: MouseEvent) => {
            if (props.closeOnBackdrop && event.target === event.currentTarget) {
              requestClose()
            }
          },
        },
        [
          h(
            'div',
            {
              ...attrs,
              role: 'dialog',
              'aria-modal': 'true',
              'aria-labelledby': props.title ? titleId : undefined,
              'aria-describedby': props.subtitle ? subtitleId : undefined,
              class: 'fc-modal',
              style: { maxWidth: maxWidthStyle.value },
            },
            [
              hasHeader
                ? h('header', { class: 'fc-modal__header' }, [
                    h('div', { class: 'fc-modal__heading' }, [
                      slots.header
                        ? slots.header()
                        : [
                            props.title
                              ? h('h2', { id: titleId, class: 'fc-modal__title' }, props.title)
                              : null,
                            props.subtitle
                              ? h(
                                  'p',
                                  { id: subtitleId, class: 'fc-modal__subtitle' },
                                  props.subtitle,
                                )
                              : null,
                          ],
                    ]),
                    props.closable
                      ? h(
                          'button',
                          {
                            type: 'button',
                            class: 'fc-modal__close',
                            'aria-label': '关闭对话框',
                            onClick: requestClose,
                          },
                          [
                            h(
                              'svg',
                              {
                                width: 15,
                                height: 15,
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
              h('div', { class: 'fc-modal__body' }, slots.default ? slots.default() : undefined),
              slots.footer ? h('footer', { class: 'fc-modal__footer' }, slots.footer()) : null,
            ],
          ),
        ],
      )
    }

    return () => {
      if (props.teleportTo === false || typeof document === 'undefined') {
        return renderDialog()
      }
      return h(Teleport, { to: props.teleportTo }, [renderDialog()])
    }
  },
})
