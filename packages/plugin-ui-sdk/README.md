# @fuckclassroom/plugin-ui-sdk

Use this ESM package in a FuckClassroom Plugin UI API v1 child WebView. The desktop app serves the plugin bundle on its loopback origin and opens the view with a short-lived child ticket.

## Install in a separate plugin repository

Build and pack the SDK from a fixed SDK release tag in the FuckClassroom repository.

```sh
corepack pnpm --dir packages/plugin-ui-sdk run build
cd packages/plugin-ui-sdk
npm pack
```

Install the resulting `fuckclassroom-plugin-ui-sdk-1.0.0.tgz` in your plugin repository with `npm install ./fuckclassroom-plugin-ui-sdk-1.0.0.tgz`. For CI, publish that package tarball as a release asset attached to the fixed Git tag, install the exact asset URL with `npm install <release-tarball-url>`, and commit the lockfile. A repository source archive from GitHub is different from the built SDK tarball. Bundle the SDK and any frontend dependencies into the plugin's own static assets so the WebView can load them offline.

## Use in a child WebView

```ts
import { createPluginUiClient, PluginApiError } from '@fuckclassroom/plugin-ui-sdk'

const client = createPluginUiClient()
const unsubscribe = client.onThemeChange(({ theme }) => {
  console.log('Theme changed to', theme)
})
await client.init()

try {
  const reply = await client.rpc<{ title: string }>('my_plugin.get_summary')
  document.title = reply.title
} catch (error) {
  if (!(error instanceof PluginApiError)) throw error
  console.error(error.status, error.detail)
}

const media = await client.signMedia({
  root: 'outputs',
  path: 'lesson/video.mp4',
  purpose: 'video',
})
document.querySelector('video')!.src = media.fullUrl

// Call on app or component teardown.
unsubscribe()
client.destroy()
```

- `init()` infers the plugin ID from `/plugin-ui/<pluginId>/...`, reads `#child=<viewId>` and fetches the corresponding bridge configuration. An explicit `pluginId` must match a plugin URL. The optional `baseUrl` must be a loopback HTTP origin and match the originating loopback WebView.
- `onThemeChange()` subscribes to the initial theme and subsequent changes. The SDK applies `data-theme` and supported CSS variables itself.
- `apiFetch<T>('path')` fetches a plugin-scoped API route and parses its JSON. Pass a `RequestInit` for POST bodies, headers or cancellation. HTTP errors expose `status` and `detail`. A 204 response resolves to `undefined`.
- `signMedia()` returns the relative `url`, absolute `fullUrl`, Unix-seconds `expiresAt`, MIME `contentType` and byte `size`. Use `fullUrl` in media elements or as the source for hls.js. For a plugin-owned HLS route that requires bearer auth, use `getScopedToken()` in `xhrSetup` only after checking the request URL is inside your plugin API scope.
- `getIdentity()` returns a snapshot after initialization. The scoped token is kept in memory until `destroy()`, page unload or view revocation. Create a new client to initialize another view.
