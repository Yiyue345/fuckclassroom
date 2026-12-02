declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<Record<string, unknown>, Record<string, unknown>, unknown>
  export default component
}

declare module '@fuckclassroom/ui-kit/tokens.css' {}
declare module '@fuckclassroom/ui-kit/styles.css' {}
