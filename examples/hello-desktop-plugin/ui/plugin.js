import { HOST_ORIGINS, PluginBridgeClient, hostConfigMessage, readPluginMessage } from './index.js'

const fragment = new URLSearchParams(window.location.hash.slice(1))
const childTicket = fragment.get('child')
const viewId = childTicket || fragment.get('frame')
const identity = { pluginId: 'hello-desktop', viewId }
const status = document.querySelector('#status')
const run = document.querySelector('#run')
const controller = new AbortController()

if (viewId && /^[a-f0-9]{64}$/.test(viewId) && (childTicket || window.parent !== window)) {
  const bridge = new PluginBridgeClient(identity, {
    peer: childTicket ? window : window.parent,
    allowedOrigins: childTicket ? [window.location.origin] : HOST_ORIGINS,
    initialTargetOrigin: childTicket ? window.location.origin : '*',
    onConfig() {
      if (run.disabled && !running) void check()
    },
  })
  let running = false
  async function check() {
    running = true
    run.disabled = true
    status.textContent = '正在执行 6 项隔离安全自检…'
    try {
      const report = await bridge.runSecurityChecks()
      bridge.report(report)
      const checks = Object.values(report.checks)
      const passed = checks.filter(Boolean).length
      const ipcText = report.commandBlocked ? '高权限 IPC 已拦截' : '高权限 IPC 未拦截'
      status.textContent = `已完成安全自检：${passed}/${checks.length} 项通过（${ipcText}）。`
    } finally {
      running = false
      run.disabled = false
    }
  }

  run.addEventListener('click', () => void check())
  bridge.connect()
  if (childTicket) startChildBridge()
  window.addEventListener('pagehide', () => {
    controller.abort()
    bridge.disconnect()
  }, { once: true })

  // Tauri child WebViews have no parent DOM. Relay only the theme, plugin
  // token, and report, and use the same postMessage protocol inside the view.
  function startChildBridge() {
    const authorization = { Authorization: `Bearer ${childTicket}` }
    const endpoint = '/desktop-bridge/hello'
    const signal = controller.signal
    window.addEventListener('message', (event) => {
      if (event.source !== window || event.origin !== window.location.origin) return
      const message = readPluginMessage(event.data, identity)
      if (message?.type !== 'plugin.report') return
      void fetch(endpoint, {
        method: 'POST', signal, redirect: 'error', credentials: 'omit',
        headers: { ...authorization, 'Content-Type': 'application/json' },
        body: JSON.stringify(message.report),
      }).then((response) => {
        if (!response.ok) status.textContent = 'AppShell 已关闭当前插件视图。'
      }).catch(() => {
        if (!signal.aborted) status.textContent = '无法将自检结果回报给 AppShell。'
      })
    }, { signal })

    let lastConfig = ''
    async function pollTheme() {
      try {
        const response = await fetch(endpoint, {
          headers: authorization, signal, cache: 'no-store', redirect: 'error', credentials: 'omit',
        })
        if (!response.ok) {
          status.textContent = 'AppShell 已关闭当前插件视图。'
          run.disabled = true
          bridge.disconnect()
          return
        }
        const raw = await response.text()
        if (raw !== lastConfig) {
          lastConfig = raw
          window.postMessage(hostConfigMessage(identity, JSON.parse(raw)), window.location.origin)
        }
      } catch {
        if (!signal.aborted) status.textContent = '正在等待 AppShell 连接…'
      }
      if (!signal.aborted) window.setTimeout(pollTheme, 700)
    }
    void pollTheme()
  }
}
