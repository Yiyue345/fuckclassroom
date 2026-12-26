<script setup lang="ts">
import { invoke } from '@tauri-apps/api/core'
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { diagnostics } from '../preferences'
import { usePluginsStore } from '../stores/plugins'
import { useRuntimeStore } from '../stores/runtime'
import { useUpdaterStore } from '../stores/updater'

const REPO_URL = 'https://github.com/Yiyue345/fuckclassroom'

const router = useRouter()
const runtime = useRuntimeStore()
const plugins = usePluginsStore()
const updater = useUpdaterStore()

function formatVersion(raw: string | null | undefined): string {
  const cleaned = (raw ?? '').trim().replace(/^v/i, '')
  return cleaned ? `v${cleaned}` : ''
}

const currentVersionText = computed(() =>
  formatVersion(updater.status.currentVersion || runtime.runtimeInfo?.app_version),
)

const availableVersionText = computed(() => formatVersion(updater.status.availableVersion))

function openRepo() {
  void invoke('open_external_url', { url: REPO_URL })
}
</script>

<template>
  <div class="about-panel">
    <div class="about-brand-row">
      <div class="about-brand">
        <svg
          class="about-brand-icon"
          width="36"
          height="36"
          viewBox="0 0 128 128"
          fill="none"
          shape-rendering="geometricPrecision"
          aria-hidden="true"
        >
          <rect x="4" y="4" width="120" height="120" rx="24" fill="#375BD2" />
          <rect x="33" y="33" width="63" height="10" fill="#FFFFFF" />
          <rect x="33" y="60" width="52" height="10" fill="#FFFFFF" />
          <rect x="33" y="87" width="39" height="10" fill="#FFFFFF" />
        </svg>
        <div class="about-brand-copy">
          <h2 class="about-brand-title">FuckClassroom</h2>
          <span v-if="currentVersionText" class="about-brand-version">{{ currentVersionText }}</span>
        </div>
      </div>

      <div class="about-brand-actions">
        <button
          v-if="updater.isReadyToInstall"
          type="button"
          class="primary"
          :disabled="updater.busy || updater.isInstalling"
          @click="updater.requestInstallUpdate()"
        >
          重启并安装<template v-if="availableVersionText"> ({{ availableVersionText }})</template>
        </button>
        <button
          v-else-if="updater.isDownloading"
          type="button"
          class="btn-subtle"
          disabled
        >
          下载中{{ updater.downloadPercent != null ? ` ${updater.downloadPercent}%` : '…' }}
        </button>
        <button
          v-else-if="updater.hasAvailableUpdate"
          type="button"
          class="primary"
          :disabled="updater.busy"
          @click="updater.downloadUpdate()"
        >
          下载 {{ availableVersionText }}
        </button>
        <button
          v-else-if="updater.isConfigured"
          type="button"
          class="btn-subtle"
          :disabled="updater.busy || updater.isChecking"
          @click="updater.checkForUpdates()"
        >
          {{ updater.isChecking ? '检查中…' : '检查更新' }}
        </button>
      </div>
    </div>

    <div class="about-rows">
      <div class="about-row">
        <span class="about-row-label">项目仓库</span>
        <div class="about-row-right">
          <span class="about-row-value">github.com/Yiyue345/fuckclassroom</span>
          <button type="button" class="btn-subtle btn-compact" @click="openRepo">
            打开 ↗
          </button>
        </div>
      </div>

      <div class="about-row">
        <span class="about-row-label">数据目录</span>
        <div class="about-row-right">
          <button
            type="button"
            class="btn-subtle btn-compact"
            @click="runtime.openManagedDir('data')"
          >
            打开目录
          </button>
        </div>
      </div>

      <div class="about-row">
        <span class="about-row-label">日志目录</span>
        <div class="about-row-right">
          <button
            type="button"
            class="btn-subtle btn-compact"
            @click="runtime.openManagedDir('logs')"
          >
            打开目录
          </button>
        </div>
      </div>

      <div class="about-row">
        <span class="about-row-label">已启用插件</span>
        <div class="about-row-right">
          <span class="about-row-value">{{ plugins.enabledCount }} 个</span>
          <button
            type="button"
            class="btn-subtle btn-compact"
            @click="router.push('/plugins')"
          >
            插件管理
          </button>
        </div>
      </div>

      <div v-if="diagnostics && plugins.overview" class="about-row">
        <span class="about-row-label">Plugin API</span>
        <div class="about-row-right">
          <span class="about-row-value">v{{ plugins.overview.api_version }}</span>
        </div>
      </div>

      <div v-if="diagnostics && plugins.plugins.length" class="about-row">
        <span class="about-row-label">Plugin RPC API</span>
        <div class="about-row-right">
          <span class="about-row-value">v{{ plugins.plugins[0].current_rpc_api_version }}</span>
        </div>
      </div>
    </div>
  </div>
</template>
