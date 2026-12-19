import type { App, Plugin } from 'vue'
import { FcExpander } from './components/FcExpander.js'
import { FcBadge } from './components/FcBadge.js'
import { FcBanner } from './components/FcBanner.js'
import { FcButton } from './components/FcButton.js'
import { FcCard } from './components/FcCard.js'
import { FcDataTable } from './components/FcDataTable.js'
import { FcEmptyState } from './components/FcEmptyState.js'
import { FcModal } from './components/FcModal.js'
import { FcProgressBar } from './components/FcProgressBar.js'
import { FcSearchInput } from './components/FcSearchInput.js'
import { FcStatCard } from './components/FcStatCard.js'
import { FcSwitch } from './components/FcSwitch.js'
import { FcTabs } from './components/FcTabs.js'

export {
  FcExpander,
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
}

export { usePendingSubmit } from './utils/usePendingSubmit.js'
export { computeVirtualWindow } from './utils/virtualScroll.js'
export type { VirtualWindow, VirtualWindowInput } from './utils/virtualScroll.js'

export { THEME_TOKEN_NAMES } from './types.js'
export type {
  FcBadgeSize,
  FcBannerTone,
  FcButtonSize,
  FcButtonVariant,
  FcProgressTone,
  FcSortDirection,
  FcTabItem,
  FcTableColumn,
  FcTableSortChange,
  FcTabsVariant,
  FcTone,
  ThemeTokenName,
} from './types.js'

const ALL_COMPONENTS = {
  FcExpander,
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
} as const

export const FcUiKit: Plugin = {
  install(app: App) {
    for (const [name, component] of Object.entries(ALL_COMPONENTS)) {
      app.component(name, component)
    }
  },
}

export default FcUiKit
