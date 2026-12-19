import { onBeforeUnmount, ref } from 'vue'

// Keep the operation local until the undo window closes. A released seat cannot be guaranteed back.
export function usePendingSubmit() {
  const remaining = ref(0)
  let timer: ReturnType<typeof setInterval> | undefined
  let resolve: ((submit: boolean) => void) | undefined
  function settle(submit: boolean) {
    clearInterval(timer)
    remaining.value = 0
    resolve?.(submit)
    resolve = undefined
  }
  const undo = () => settle(false)
  onBeforeUnmount(undo)
  return {
    remaining, undo,
    waitForSubmit() {
      if (resolve) return Promise.resolve(false)
      return new Promise<boolean>(done => {
        resolve = done
        remaining.value = 3
        timer = setInterval(() => {
          if (--remaining.value === 0) settle(true)
        }, 1000)
      })
    },
  }
}
