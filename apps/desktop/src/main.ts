import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'
import App from './App.vue'
import EventMonitor from './views/EventMonitor.vue'
import IsolationLab from './views/IsolationLab.vue'
import MediaLab from './views/MediaLab.vue'
import './lab.css'

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', redirect: '/isolation' },
    { path: '/isolation', component: IsolationLab },
    { path: '/media', component: MediaLab },
    { path: '/events', component: EventMonitor },
  ],
})

createApp(App).use(createPinia()).use(router).mount('#app')
