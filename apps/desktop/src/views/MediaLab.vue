<script setup lang="ts">
import Hls from 'hls.js'
import { nextTick, onUnmounted, ref, watch } from 'vue'
import { errorText } from '../bridge'
import type { MediaAsset } from '../bridge'
import { useLabStore } from '../store'

defineOptions({ name: 'MediaLab' })

type Check = { passed: boolean; detail: string }
type CheckName = 'firstRange' | 'secondRange' | 'tampered' | 'hls'

const lab = useLabStore()
const wav = ref<MediaAsset>()
const wavPlayer = ref<HTMLAudioElement>()
const hlsPlayer = ref<HTMLAudioElement>()
const checks = ref<Partial<Record<CheckName, Check>>>({})
const issue = ref('')
const running = ref(false)

const rows: { key: CheckName; label: string; hint: string }[] = [
  { key: 'firstRange', label: '首次 Range 分段请求', hint: 'bytes=0-1023 · 期望 HTTP 206' },
  { key: 'secondRange', label: '同一会话二次 Range 复用', hint: 'bytes=1024-2047 · 验证非单次即废' },
  { key: 'tampered', label: '篡改签名路径拦截', hint: '替换为 /demo-hls · 期望 HTTP 403' },
  { key: 'hls', label: 'hls.js Bearer 鉴权播放', hint: '无 Token 返 403 · xhrSetup 载入 m3u8 与分片' },
]

let controller: AbortController | undefined
let player: Hls | undefined

function stop() {
  controller?.abort()
  player?.destroy()
  player = undefined
}

async function runRangeChecks(signal: AbortSignal) {
  const asset = await lab.request<MediaAsset>('/api/v1/host/media-token', {
    method: 'POST', body: JSON.stringify({ asset_id: 'demo-wav' }), signal,
  })
  if (signal.aborted) return
  wav.value = asset
  await nextTick()
  wavPlayer.value?.load()
  const ranges = [
    { key: 'firstRange', start: 0, end: 1023 },
    { key: 'secondRange', start: 1024, end: 2047 },
  ] as const
  for (const { key, start, end } of ranges) {
    const response = await fetch(asset.url, {
      headers: { Range: `bytes=${start}-${end}` }, signal, cache: 'no-store',
    })
    const bytes = await response.arrayBuffer()
    const contentRange = response.headers.get('Content-Range')
    const passed = response.status === 206 && bytes.byteLength === 1024
      && response.headers.get('Content-Length') === '1024'
      && response.headers.get('Accept-Ranges') === 'bytes'
      && contentRange === `bytes ${start}-${end}/${asset.size}`
    if (signal.aborted) return
    checks.value[key] = { passed, detail: `HTTP ${response.status} · ${contentRange ?? '缺少 Content-Range'}` }
  }
  const altered = new URL(asset.url)
  altered.pathname = '/api/v1/media/stream/demo-hls'
  const response = await fetch(altered, { signal, cache: 'no-store' })
  if (!signal.aborted) checks.value.tampered = { passed: response.status === 403, detail: `HTTP ${response.status}` }
}

async function startHls(signal: AbortSignal) {
  const config = lab.config
  const media = hlsPlayer.value
  if (!config || !media) return
  if (!Hls.isSupported()) {
    checks.value.hls = { passed: false, detail: '当前 WebView 不支持 Media Source Extensions' }
    return
  }
  const path = '/api/v1/media/hls/demo-hls/'
  const playlistUrl = new URL(`${path}index.m3u8`, config.baseUrl).href
  const bare = await fetch(playlistUrl, { signal, cache: 'no-store' })
  if (signal.aborted) return
  if (bare.status !== 403) {
    checks.value.hls = { passed: false, detail: `未鉴权请求返回 HTTP ${bare.status}（期望 403）` }
    return
  }

  const authorizedRequests = new Set<string>()
  const instance = new Hls({
    enableWorker: false,
    xhrSetup(xhr, url) {
      const target = new URL(url, config.baseUrl)
      if (target.origin !== config.baseUrl || !target.pathname.startsWith(path)) {
        throw new Error('HLS 请求超出了允许的演示资源路径')
      }
      if (xhr.readyState === XMLHttpRequest.UNSENT) xhr.open('GET', target.href, true)
      xhr.setRequestHeader('Authorization', `Bearer ${config.sessionToken}`)
      authorizedRequests.add(target.href)
    },
  })
  player = instance
  let manifestLoaded = false
  instance.on(Hls.Events.MANIFEST_LOADED, () => {
    manifestLoaded = authorizedRequests.has(playlistUrl)
  })
  instance.on(Hls.Events.FRAG_LOADED, (_event, data) => {
    if (signal.aborted || !manifestLoaded || !authorizedRequests.has(data.frag.url)) return
    checks.value.hls = { passed: true, detail: 'Bearer 播放列表与 MPEG-TS 分片已加载' }
  })
  instance.on(Hls.Events.ERROR, (_event, data) => {
    if (!signal.aborted && data.fatal) {
      checks.value.hls = { passed: false, detail: `HLS 致命错误：${data.details}` }
    }
  })
  instance.on(Hls.Events.MEDIA_ATTACHED, () => instance.loadSource(playlistUrl))
  instance.attachMedia(media)
}

async function run() {
  if (!lab.ready) return
  stop()
  const runController = new AbortController()
  controller = runController
  const { signal } = runController
  checks.value = {}
  issue.value = ''
  running.value = true
  try {
    await nextTick()
    if (signal.aborted) return
    const results = await Promise.allSettled([runRangeChecks(signal), startHls(signal)])
    const [rangeResult, hlsResult] = results
    if (signal.aborted) return
    if (rangeResult.status === 'rejected') issue.value = errorText(rangeResult.reason)
    if (hlsResult.status === 'rejected') checks.value.hls = { passed: false, detail: errorText(hlsResult.reason) }
  } finally {
    if (!signal.aborted) running.value = false
  }
}

watch(() => lab.ready, (ready) => {
  if (ready) void run()
  else {
    stop()
    running.value = false
  }
}, { immediate: true })
onUnmounted(stop)
</script>

<template>
  <div class="lab-grid">
    <section class="panel" aria-labelledby="playback-title">
      <div class="panel-heading">
        <div>
          <h2 id="playback-title">数据面流媒体播放器</h2>
          <p>验证本地 HTTP 流式透传与拖动进度条（无 IPC Base64 内存拷贝）</p>
        </div>
        <button class="primary" type="button" :disabled="!lab.ready || running" @click="run">
          {{ running ? '校验中…' : '重新执行媒体校验' }}
        </button>
      </div>

      <div class="media-card">
        <div class="media-card-head">
          <h3>签名 WAV 音频 · 440 Hz 测试音</h3>
          <span class="pill pill-primary">HMAC 路径绑定</span>
        </div>
        <audio ref="wavPlayer" :src="wav?.url" controls preload="metadata" aria-label="签名 WAV 音频播放器" />
        <p class="media-meta">
          {{ wav?.size ? `体积 ${(wav.size / 1024).toFixed(1)} KiB · 时长 ${wav.duration}s · 支持多次 HTTP 206 Range 拖动` : '等待 Sidecar 签发媒体会话 URL…' }}
        </p>
      </div>

      <div class="media-card">
        <div class="media-card-head">
          <h3>HLS 流媒体 · MPEG-2 TS / AAC</h3>
          <span class="pill pill-neutral">hls.js xhrSetup</span>
        </div>
        <audio ref="hlsPlayer" controls aria-label="HLS 音频播放器" />
        <p class="media-meta">由 Sidecar 动态生成 3 段合法 TS 分片，经 Bearer 请求头鉴权拉取。</p>
      </div>

      <p v-if="issue" class="error-text" role="alert">{{ issue }}</p>
    </section>

    <section class="panel" aria-labelledby="media-title">
      <div class="panel-heading">
        <div>
          <h2 id="media-title">自动化媒体校验结果</h2>
          <p>覆盖 Range 复用、签名防篡改与 HLS 鉴权链路</p>
        </div>
      </div>
      <table class="matrix">
        <thead>
          <tr>
            <th scope="col">校验项目</th>
            <th scope="col">结果</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.key">
            <th scope="row">
              {{ row.label }}
              <span class="detail-note">{{ row.hint }}</span>
            </th>
            <td>
              <span
                class="pill"
                :class="checks[row.key] ? (checks[row.key]?.passed ? 'pill-pass' : 'pill-fail') : 'pill-neutral'"
              >
                {{ checks[row.key] ? (checks[row.key]?.passed ? '通过' : '失败') : '待测' }}
              </span>
              <span v-if="checks[row.key]" class="detail-note">{{ checks[row.key]?.detail }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>
