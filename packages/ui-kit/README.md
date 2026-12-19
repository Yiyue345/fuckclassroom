# @fuckclassroom/ui-kit

FuckClassroom 桌面端（Tauri 2 + Vue 3）与插件子 WebView 共享的设计系统与组件库。

- **零外部 CDN 依赖**：全部图标采用内联 SVG，字体采用系统中文无衬线与等宽字体栈，完全支持本地离线运行。
- **明暗主题完全一致**：`tokens.css` 完整覆盖 `@fuckclassroom/plugin-ui-sdk` 中的全部 19 个 `THEME_TOKENS`，自动响应宿主的 `html[data-theme="dark"]` 与动态 CSS 变量注入。
- **高性能虚拟滚动表格**：内置 `FcDataTable` 支持 5,000+ 课程数据行稳定 60fps 滚动，无需引入第三方表格库。

## 在独立插件仓库中安装

在 FuckClassroom 主仓库的固定发布 Tag 下分别构建并打包 `@fuckclassroom/plugin-ui-sdk` 与 `@fuckclassroom/ui-kit`：

```sh
corepack pnpm --dir packages/plugin-ui-sdk run build
(cd packages/plugin-ui-sdk && npm pack)

corepack pnpm --dir packages/ui-kit run build
(cd packages/ui-kit && npm pack)
```

在独立插件仓库中安装生成的 `.tgz` 包（或在 CI 中将产物作为 GitHub Release Asset 挂载到固定 Git Tag 并锁定其 URL 与 lockfile）：

```sh
npm install ./fuckclassroom-plugin-ui-sdk-1.0.0.tgz ./fuckclassroom-ui-kit-1.0.0.tgz
```

> **提示**：请将插件的 Vue 入口和 `@fuckclassroom/ui-kit` / `@fuckclassroom/plugin-ui-sdk` 一起打包进插件自身的静态产物目录中，以保证子 WebView 在无外网环境下离线加载。GitHub 自动生成的源码压缩包不包含 `dist/` 编译产物，不可直接作为 npm 依赖安装。

## 在插件子 WebView 中配合 `@fuckclassroom/plugin-ui-sdk` 使用

```ts
import { createApp } from 'vue'
import { createPluginUiClient } from '@fuckclassroom/plugin-ui-sdk'
import '@fuckclassroom/ui-kit/tokens.css'
import '@fuckclassroom/ui-kit/styles.css'
import App from './App.vue'

const client = createPluginUiClient()
await client.init() // 自动同步宿主明暗主题与 19 项 THEME_TOKENS CSS 变量

const app = createApp(App)
app.provide('pluginClient', client)
app.mount('#app')
```

在组件中按需导入（完整 TypeScript 类型支持）：

```vue
<script setup lang="ts">
import { ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcDataTable,
  FcEmptyState,
  FcModal,
  FcProgressBar,
  FcSearchInput,
  FcStatCard,
  FcSwitch,
  FcTabs,
  type FcTableColumn,
} from '@fuckclassroom/ui-kit'

const keyword = ref('')
const columns: FcTableColumn[] = [
  { key: 'code', label: '课程号', width: 120, numeric: true },
  { key: 'name', label: '课程名称', sortable: true },
  { key: 'teacher', label: '任课教师', width: 140 },
]
</script>
```

## 导出清单

| 导出入口 | 说明 |
| --- | --- |
| `@fuckclassroom/ui-kit` | 13 个 Vue 3 组件、`usePendingSubmit`、`computeVirtualWindow`、`THEME_TOKEN_NAMES`、TypeScript 类型与 `FcUiKit` Vue 插件 |
| `@fuckclassroom/ui-kit/tokens.css` | 19 项 `THEME_TOKENS`（含 `@property` 平滑过渡）、间距、圆角、阴影及 `prefers-reduced-motion` |
| `@fuckclassroom/ui-kit/styles.css` | 全部 `.fc-*` 组件样式（完全基于 CSS 变量，自动适配浅色/深色主题） |

### 组件列表

- `FcButton`：支持 `primary` / `secondary` / `ghost` / `danger`、`sm` / `md` / `lg`、`loading`、`disabled`、`block`
- `FcBadge`：状态徽标（`neutral` / `primary` / `success` / `warning` / `danger`、`dot`、`pulse`、`size`）
- `FcCard`：内容卡片（`title`、`subtitle`、`padded`、`hoverable`、`header` / `actions` / `footer` 插槽）
- `FcBanner`：内联提示条（`info` / `success` / `warning` / `danger`、`title`、`dismissible`、`action` 插槽）
- `FcStatCard`：指标统计卡（等宽数字 `tabular-nums`、`label`、`value`、`hint`、`tone`）
- `FcProgressBar`：进度条（0–100 确定进度、`indeterminate` 不定进度、`tone`、`label`、`showPercent`）
- `FcEmptyState`：空状态占位（`title`、`description`、`icon` / `action` 插槽）
- `FcExpander` 使用原生折叠控件，传入 `title` 并在默认插槽放置二级选项。传入 `open` 可默认展开。
- `usePendingSubmit()` 返回 `remaining`、`waitForSubmit()` 和 `undo()`。调用方只在等待结果为 `true` 时提交。三秒内撤销、组件卸载或重复调用均返回 `false`。
- `FcTabs`：无障碍标签页（支持键盘方向键与 `Home`/`End` 导航、`badge`、`disabled`）
- `FcSwitch`：无障碍开关（`role="switch"`、`label`、`description`、`disabled`）
- `FcSearchInput`：搜索框（即时或防抖 `debounce`、清空按钮、`loading`）
- `FcModal`：无障碍对话框（`role="dialog"`、`Esc` 关闭、`width`、`footer` 插槽）
- `FcDataTable`：内置虚拟滚动表格（默认 `rowHeight=44`、`maxHeight=520`、`virtual=true`，支持排序、加载态、自定义单元格插槽）
