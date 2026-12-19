import { defineComponent, h } from 'vue'

export const FcExpander = defineComponent({
  name: 'FcExpander',
  props: { title: { type: String, required: true } },
  setup(props, { slots }) {
    return () => h('details', { class: 'fc-expander' }, [
      h('summary', slots.summary?.() ?? props.title),
      h('div', { class: 'fc-expander__body' }, slots.default?.()),
    ])
  },
})
