<script setup lang="ts">
import { diagnostics } from '../preferences'
import { useRuntimeStore } from '../stores/runtime'
import { invoke } from '@tauri-apps/api/core'
import { usePluginsStore } from '../stores/plugins'
const runtime = useRuntimeStore()
const plugins = usePluginsStore()
</script>
<template>
  <section class="card">
    <h2>关于 FuckClassroom</h2>
    <p>应用版本 {{ runtime.runtimeInfo?.app_version }}</p>
    <p v-if="diagnostics && plugins.overview">Plugin API v{{ plugins.overview.api_version }}</p>
    <p v-if="diagnostics && plugins.plugins.length">Plugin RPC API v{{ plugins.plugins[0].current_rpc_api_version }}</p>
    <button class="btn-subtle" @click="invoke('open_external_url',{url:'https://github.com/Yiyue345/fuckclassroom'})">项目仓库 ↗</button>
  </section>
</template>
