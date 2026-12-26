import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import App from './App.vue'
import AccountsView from './views/AccountsView.vue'
import EventMonitor from './views/EventMonitor.vue'
import IsolationLab from './views/IsolationLab.vue'
import OverviewView from './views/OverviewView.vue'
import PluginHostView from './views/PluginHostView.vue'
import PluginsView from './views/PluginsView.vue'
import SettingsView from './views/SettingsView.vue'
import TasksView from './views/TasksView.vue'
import './lab.css'
import './styles/desktop.css'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/overview' },
    { path: '/overview', component: OverviewView },
    { path: '/plugins', component: PluginsView },
    { path: '/tasks', component: TasksView },
    { path: '/about', redirect: { path: '/settings', query: { section: 'about' } } },
    { path: '/settings', component: SettingsView },
    { path: '/accounts', component: AccountsView },
    { path: '/plugin/:pluginId', component: PluginHostView },
    { path: '/events', component: EventMonitor },
    { path: '/isolation', component: IsolationLab },
    { path: '/media', component: () => import('./views/MediaLab.vue') },
    ...(import.meta.env.DEV
      ? [{ path: '/dev-source', component: () => import('./views/DevSourceView.vue') }]
      : []),
  ],
})

createApp(App).use(createPinia()).use(router).mount('#app')
