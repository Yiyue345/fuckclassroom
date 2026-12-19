use crate::sidecar::SidecarManager;
use serde::Serialize;
use std::sync::{Arc, Mutex};
use tauri::{
    webview::NewWindowResponse, AppHandle, LogicalPosition, Manager, Rect, Url, Webview,
    WebviewBuilder, WebviewUrl,
};
use uuid::Uuid;

const DEFAULT_MAX_CACHED: usize = 2;
const MAX_CACHED: usize = 8;
pub(crate) const PHASE0_CHILD_LABEL: &str = "plugin-sandbox-hello";

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PluginViewPoolSnapshot {
    max_cached: usize,
    active_plugin_id: Option<String>,
    global_overlay_hidden: bool,
    // Least recently used first. The host can compare snapshots to revoke evicted sessions.
    views: Vec<PluginViewSnapshot>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct PluginViewSnapshot {
    plugin_id: String,
    label: String,
    keep_alive: bool,
    visible: bool,
}

pub(crate) trait ChildView {
    fn set_visible(&self, visible: bool) -> Result<(), String>;
    fn resize(&self, bounds: Rect) -> Result<(), String>;
    fn close(&self) -> Result<(), String>;
}

impl ChildView for Webview {
    fn set_visible(&self, visible: bool) -> Result<(), String> {
        if visible { self.show() } else { self.hide() }.map_err(|error| error.to_string())
    }

    fn resize(&self, bounds: Rect) -> Result<(), String> {
        self.set_bounds(bounds).map_err(|error| error.to_string())
    }

    fn close(&self) -> Result<(), String> {
        Webview::close(self).map_err(|error| error.to_string())
    }
}

struct PluginView<V> {
    plugin_id: String,
    url: Url,
    keep_alive: bool,
    child: V,
}

pub(crate) struct PluginViewPool<V = Webview> {
    views: Vec<PluginView<V>>,
    max_cached: usize,
    active_plugin_id: Option<String>,
    global_overlay_hidden: bool,
    sidecar_session: Option<Uuid>,
}

impl<V> Default for PluginViewPool<V> {
    fn default() -> Self {
        Self {
            views: Vec::new(),
            max_cached: DEFAULT_MAX_CACHED,
            active_plugin_id: None,
            global_overlay_hidden: false,
            sidecar_session: None,
        }
    }
}

impl<V: ChildView> PluginViewPool<V> {
    fn index(&self, plugin_id: &str) -> Option<usize> {
        self.views
            .iter()
            .position(|view| view.plugin_id == plugin_id)
    }

    pub(crate) fn contains(&self, plugin_id: &str) -> bool {
        self.index(plugin_id).is_some()
    }

    fn active_view(&self) -> Option<&V> {
        let index = self.index(self.active_plugin_id.as_deref()?)?;
        Some(&self.views[index].child)
    }

    fn eviction_index(&self) -> Result<usize, String> {
        let mut inactive =
            self.views.iter().enumerate().filter(|(_, view)| {
                Some(view.plugin_id.as_str()) != self.active_plugin_id.as_deref()
            });
        inactive
            .clone()
            .find(|(_, view)| !view.keep_alive)
            .or_else(|| inactive.next())
            .map(|(index, _)| index)
            .ok_or_else(|| "Plugin WebView cache is full and has no inactive view to close".into())
    }

    fn close_at(&mut self, index: usize) -> Result<(), String> {
        let view = &self.views[index];
        view.child.close()?;
        if Some(view.plugin_id.as_str()) == self.active_plugin_id.as_deref() {
            self.active_plugin_id = None;
        }
        self.views.remove(index);
        Ok(())
    }

    pub(crate) fn close_all(&mut self) -> Result<(), String> {
        while !self.views.is_empty() {
            self.close_at(self.views.len() - 1)?;
        }
        self.sidecar_session = None;
        Ok(())
    }

    pub(crate) fn close(&mut self, plugin_id: &str) -> Result<(), String> {
        validate_plugin_id(plugin_id)?;
        if let Some(index) = self.index(plugin_id) {
            self.close_at(index)?;
        }
        Ok(())
    }

    fn activate(
        &mut self,
        plugin_id: String,
        url: Url,
        bounds: Rect,
        keep_alive: Option<bool>,
        create: impl FnOnce(&Url, Rect, bool) -> Result<V, String>,
    ) -> Result<PluginViewPoolSnapshot, String> {
        if let Some(index) = self.index(&plugin_id) {
            if self.views[index].url != url {
                // A rotated ticket must start a new document, including when only the fragment changed.
                self.close_at(index)?;
            }
        }
        let visible = !self.global_overlay_hidden;
        if visible && self.active_plugin_id.as_deref() != Some(&plugin_id) {
            if let Some(previous) = self.active_view() {
                previous.set_visible(false)?;
            }
        }
        let previous = self.active_plugin_id.take();
        let activated = (|| {
            let mut view = if let Some(index) = self.index(&plugin_id) {
                let child = &self.views[index].child;
                child.resize(bounds)?;
                child.set_visible(visible)?;
                self.views.remove(index)
            } else {
                if self.views.len() == self.max_cached {
                    self.close_at(self.eviction_index()?)?;
                }
                PluginView {
                    child: create(&url, bounds, visible)?,
                    plugin_id: plugin_id.clone(),
                    url,
                    keep_alive: false,
                }
            };
            if let Some(keep_alive) = keep_alive {
                view.keep_alive = keep_alive;
            }
            self.views.push(view);
            self.active_plugin_id = Some(plugin_id);
            Ok(self.snapshot())
        })();
        if activated.is_err() {
            if let Some(index) = previous.as_deref().and_then(|id| self.index(id)) {
                self.views[index].child.set_visible(visible)?;
                self.active_plugin_id = previous;
            }
        }
        activated
    }

    pub(crate) fn resize_active(&self, bounds: Rect) -> Result<(), String> {
        if let Some(child) = self.active_view() {
            child.resize(bounds)?;
        }
        Ok(())
    }

    pub(crate) fn set_keep_alive(
        &mut self,
        plugin_id: &str,
        keep_alive: bool,
    ) -> Result<(), String> {
        validate_plugin_id(plugin_id)?;
        let index = self
            .index(plugin_id)
            .ok_or("Plugin WebView is not mounted")?;
        self.views[index].keep_alive = keep_alive;
        Ok(())
    }

    pub(crate) fn set_visible(&mut self, visible: bool) -> Result<(), String> {
        if let Some(child) = self.active_view() {
            child.set_visible(visible)?;
        }
        self.global_overlay_hidden = !visible;
        Ok(())
    }

    pub(crate) fn set_limit(
        &mut self,
        max_cached: usize,
    ) -> Result<PluginViewPoolSnapshot, String> {
        if !(1..=MAX_CACHED).contains(&max_cached) {
            return Err(format!(
                "Plugin WebView cache limit must be from 1 to {MAX_CACHED}"
            ));
        }
        while self.views.len() > max_cached {
            self.close_at(self.eviction_index()?)?;
        }
        self.max_cached = max_cached;
        Ok(self.snapshot())
    }

    pub(crate) fn snapshot(&self) -> PluginViewPoolSnapshot {
        PluginViewPoolSnapshot {
            max_cached: self.max_cached,
            active_plugin_id: self.active_plugin_id.clone(),
            global_overlay_hidden: self.global_overlay_hidden,
            views: self
                .views
                .iter()
                .map(|view| PluginViewSnapshot {
                    label: plugin_label(&view.plugin_id),
                    keep_alive: view.keep_alive,
                    visible: !self.global_overlay_hidden
                        && self.active_plugin_id.as_deref() == Some(view.plugin_id.as_str()),
                    plugin_id: view.plugin_id.clone(),
                })
                .collect(),
        }
    }
}

impl PluginViewPool {
    pub(crate) fn close_children(
        &mut self,
        app: &AppHandle,
    ) -> Result<PluginViewPoolSnapshot, String> {
        // The Phase 0 lab can still mount a child outside the cache.
        if !self.contains("hello") {
            if let Some(child) = app.get_webview(PHASE0_CHILD_LABEL) {
                child.close().map_err(|error| error.to_string())?;
            }
        }
        self.close_all()?;
        Ok(self.snapshot())
    }

    pub(crate) fn mount(
        &mut self,
        app: &AppHandle,
        sidecar: Arc<SidecarManager>,
        plugin_id: String,
        url: &str,
        bounds: Rect,
        keep_alive: Option<bool>,
    ) -> Result<PluginViewPoolSnapshot, String> {
        let label = plugin_label(&plugin_id);
        let config = sidecar.config()?;
        let (url, base) = validate_url(&plugin_id, url, &config.base_url)?;
        let window = app.get_window("main").ok_or("Main window is unavailable")?;
        if self.sidecar_session != Some(config.session_id) {
            self.close_all()?;
            self.sidecar_session = Some(config.session_id);
        }
        if !self.contains(&plugin_id) && app.get_webview(&label).is_some() {
            return Err(format!("WebView label {label} is already in use"));
        }
        let prefix = plugin_prefix(&plugin_id);
        let session_id = config.session_id;
        self.activate(
            plugin_id,
            url,
            bounds,
            keep_alive,
            |url, bounds, visible| {
                let builder = WebviewBuilder::new(label, WebviewUrl::External(url.clone()))
                    .on_navigation(move |target| {
                        sidecar
                            .config()
                            .is_ok_and(|current| current.session_id == session_id)
                            && url_is_confined(target, &base, &prefix)
                    })
                    .on_new_window(|_, _| NewWindowResponse::Deny)
                    .profile_identifier(*Uuid::new_v4().as_bytes())
                    .incognito(true)
                    .focused(false);
                // Tauri initially creates child WebViews visible. Stage hidden views offscreen
                // so they never paint over an open host overlay before hide() takes effect.
                let position = if visible {
                    bounds.position
                } else {
                    LogicalPosition::new(-32_768.0, -32_768.0).into()
                };
                let child = window
                    .add_child(builder, position, bounds.size)
                    .map_err(|error| error.to_string())?;
                if !visible {
                    if let Err(error) = child.hide().and_then(|()| child.set_bounds(bounds)) {
                        let _ = child.close();
                        return Err(error.to_string());
                    }
                }
                Ok(child)
            },
        )
    }
}

pub(crate) async fn with_plugin_views<T: Send + 'static>(
    app: AppHandle,
    operation: impl FnOnce(&AppHandle, &mut PluginViewPool) -> Result<T, String> + Send + 'static,
) -> Result<T, String> {
    // Serialize native operations and state updates on the same thread. Blocking a worker
    // on a lock while add_child waits for the UI thread can otherwise deadlock sync commands.
    let handle = app.clone();
    let (send, receive) = tokio::sync::oneshot::channel();
    app.run_on_main_thread(move || {
        let state = handle.state::<Mutex<PluginViewPool>>();
        let result = state
            .try_lock()
            .map_err(|_| "Plugin WebView pool is unavailable".to_string())
            .and_then(|mut pool| operation(&handle, &mut pool));
        let _ = send.send(result);
    })
    .map_err(|error| error.to_string())?;
    receive
        .await
        .map_err(|_| "Could not access the plugin WebView pool".to_string())?
}

fn validate_plugin_id(plugin_id: &str) -> Result<(), String> {
    if (2..=64).contains(&plugin_id.len())
        && plugin_id.as_bytes()[0].is_ascii_lowercase()
        && plugin_id
            .bytes()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || b"_-".contains(&byte))
    {
        Ok(())
    } else {
        Err("Invalid plugin ID".into())
    }
}

fn plugin_label(plugin_id: &str) -> String {
    format!("plugin-sandbox-{plugin_id}")
}

fn plugin_prefix(plugin_id: &str) -> String {
    format!("/plugin-ui/{plugin_id}/")
}

fn validate_url(plugin_id: &str, url: &str, base_url: &str) -> Result<(Url, Url), String> {
    validate_plugin_id(plugin_id)?;
    let base = Url::parse(base_url).map_err(|_| "Invalid Sidecar origin")?;
    let url = Url::parse(url).map_err(|_| "Invalid plugin WebView URL")?;
    if base.scheme() != "http"
        || base.host_str() != Some("127.0.0.1")
        || !url_is_confined(&url, &base, &plugin_prefix(plugin_id))
    {
        return Err("Plugin WebView URL is outside its active Sidecar UI directory".into());
    }
    Ok((url, base))
}

fn url_is_confined(url: &Url, base: &Url, prefix: &str) -> bool {
    url.origin() == base.origin()
        && url.username().is_empty()
        && url.password().is_none()
        && url.path().strip_prefix(prefix).is_some_and(|path| {
            // Reject percent-encoded path separators and aliases before the server decodes them.
            !path.contains(['%', '\\', ':'])
                && path.split('/').all(|part| part != "." && part != "..")
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::Cell, rc::Rc};
    use tauri::LogicalSize;

    const BASE: &str = "http://127.0.0.1:49152";

    #[derive(Default)]
    struct TestView {
        visible: Cell<bool>,
        closed: Cell<bool>,
        bounds: Cell<Option<Rect>>,
    }

    impl ChildView for Rc<TestView> {
        fn set_visible(&self, visible: bool) -> Result<(), String> {
            self.visible.set(visible);
            Ok(())
        }

        fn resize(&self, bounds: Rect) -> Result<(), String> {
            self.bounds.set(Some(bounds));
            Ok(())
        }

        fn close(&self) -> Result<(), String> {
            self.closed.set(true);
            self.visible.set(false);
            Ok(())
        }
    }

    fn rect(width: f64) -> Rect {
        Rect {
            position: LogicalPosition::new(0., 10.).into(),
            size: LogicalSize::new(width, 100.).into(),
        }
    }

    fn activate(
        pool: &mut PluginViewPool<Rc<TestView>>,
        id: &str,
        ticket: &str,
        keep_alive: Option<bool>,
    ) -> Rc<TestView> {
        let url = Url::parse(&format!("{BASE}/plugin-ui/{id}/index.html#child={ticket}")).unwrap();
        pool.activate(
            id.into(),
            url,
            rect(100.),
            keep_alive,
            |_, bounds, visible| {
                let view = Rc::new(TestView::default());
                view.set_visible(visible)?;
                view.resize(bounds)?;
                Ok(view)
            },
        )
        .unwrap();
        pool.active_view().unwrap().clone()
    }

    fn ids<V: ChildView>(pool: &PluginViewPool<V>) -> Vec<&str> {
        pool.views
            .iter()
            .map(|view| view.plugin_id.as_str())
            .collect()
    }

    #[test]
    fn cached_activation_preserves_the_child_and_updates_lru_order() {
        let mut pool = PluginViewPool::default();
        let alpha = activate(&mut pool, "alpha", "one", None);
        let beta = activate(&mut pool, "beta", "two", None);
        assert!(!alpha.visible.get());
        assert!(beta.visible.get());
        assert!(Rc::ptr_eq(
            &alpha,
            &activate(&mut pool, "alpha", "one", None)
        ));
        assert_eq!(ids(&pool), ["beta", "alpha"]);
        assert!(alpha.visible.get());
        assert!(!beta.visible.get());

        let gamma = activate(&mut pool, "gamma", "three", None);
        assert_eq!(ids(&pool), ["alpha", "gamma"]);
        assert!(beta.closed.get());
        assert!(!alpha.closed.get());
        assert!(!alpha.visible.get());
        assert!(gamma.visible.get());
        assert_eq!(pool.snapshot().views[1].label, "plugin-sandbox-gamma");
    }

    #[test]
    fn keep_alive_protects_oldest_until_only_protected_entries_remain() {
        let mut pool = PluginViewPool::default();
        let alpha = activate(&mut pool, "alpha", "one", Some(true));
        let beta = activate(&mut pool, "beta", "two", None);
        let gamma = activate(&mut pool, "gamma", "three", Some(true));
        assert!(beta.closed.get());
        assert!(!alpha.closed.get());
        assert_eq!(ids(&pool), ["alpha", "gamma"]);

        activate(&mut pool, "delta", "four", None);
        assert!(alpha.closed.get());
        assert!(!gamma.closed.get());
        assert_eq!(ids(&pool), ["gamma", "delta"]);
        pool.set_keep_alive("gamma", false).unwrap();
        assert!(!pool.snapshot().views[0].keep_alive);
    }

    #[test]
    fn shrinking_keeps_the_active_child_and_limit_one_can_switch() {
        let mut pool = PluginViewPool::default();
        assert_eq!(pool.set_limit(8).unwrap().max_cached, 8);
        assert!(pool.set_limit(0).is_err());
        assert!(pool.set_limit(9).is_err());
        let alpha = activate(&mut pool, "alpha", "one", Some(true));
        let beta = activate(&mut pool, "beta", "two", Some(true));
        let gamma = activate(&mut pool, "gamma", "three", None);
        let shrunk = pool.set_limit(1).unwrap();
        assert_eq!(shrunk.active_plugin_id.as_deref(), Some("gamma"));
        assert_eq!(ids(&pool), ["gamma"]);
        assert!(alpha.closed.get() && beta.closed.get());
        assert!(gamma.visible.get());

        let delta = activate(&mut pool, "delta", "four", None);
        assert!(gamma.closed.get());
        assert!(delta.visible.get());
        assert_eq!(ids(&pool), ["delta"]);
    }

    #[test]
    fn an_open_overlay_hides_new_and_cached_views_until_explicitly_shown() {
        let mut pool = PluginViewPool::default();
        pool.set_visible(false).unwrap();
        let alpha = activate(&mut pool, "alpha", "one", None);
        let beta = activate(&mut pool, "beta", "two", None);
        assert!(pool.snapshot().global_overlay_hidden);
        assert!(!alpha.visible.get() && !beta.visible.get());
        assert!(pool.snapshot().views.iter().all(|view| !view.visible));

        pool.resize_active(rect(250.)).unwrap();
        assert_eq!(beta.bounds.get().unwrap().size, rect(250.).size);
        pool.set_visible(true).unwrap();
        assert!(!alpha.visible.get() && beta.visible.get());
        assert!(pool.snapshot().views[1].visible);

        pool.set_visible(false).unwrap();
        assert!(Rc::ptr_eq(
            &alpha,
            &activate(&mut pool, "alpha", "one", None)
        ));
        assert!(!alpha.visible.get() && !beta.visible.get());
        pool.set_visible(true).unwrap();
        assert!(alpha.visible.get() && !beta.visible.get());
        pool.close("alpha").unwrap();
        assert!(alpha.closed.get());
        assert!(pool.snapshot().active_plugin_id.is_none());
        assert!(!beta.visible.get());
    }

    #[test]
    fn active_child_tracks_sidebar_motion_even_under_an_overlay() {
        let mut pool = PluginViewPool::default();
        let child = activate(&mut pool, "classroom", "ticket", None);
        pool.set_visible(false).unwrap();
        for left in [224., 136., 52.] {
            let bounds = Rect {
                position: LogicalPosition::new(left, 42.).into(),
                size: LogicalSize::new(1280. - left, 798.).into(),
            };
            pool.resize_active(bounds).unwrap();
            let actual = child.bounds.get().unwrap();
            assert_eq!(actual.position, bounds.position);
            assert_eq!(actual.size, bounds.size);
            assert!(!child.visible.get());
        }
        pool.set_visible(true).unwrap();
        assert!(child.visible.get());
    }

    #[test]
    fn rotating_the_ticket_replaces_the_child() {
        let mut pool = PluginViewPool::default();
        let first = activate(&mut pool, "alpha", "one", None);
        let second = activate(&mut pool, "alpha", "two", None);
        assert!(first.closed.get());
        assert!(!Rc::ptr_eq(&first, &second));
        assert_eq!(ids(&pool), ["alpha"]);
        assert!(second.visible.get());
    }

    #[test]
    fn closing_all_clears_active_and_cached_children_and_can_be_repeated() {
        let mut pool = PluginViewPool::default();
        pool.set_limit(3).unwrap();
        pool.set_visible(false).unwrap();
        pool.sidecar_session = Some(Uuid::new_v4());
        let alpha = activate(&mut pool, "alpha", "one", Some(true));
        let beta = activate(&mut pool, "beta", "two", None);

        pool.close_all().unwrap();
        pool.close_all().unwrap();
        let snapshot = pool.snapshot();
        assert!(alpha.closed.get() && beta.closed.get());
        assert!(snapshot.views.is_empty());
        assert!(snapshot.active_plugin_id.is_none());
        assert!(pool.sidecar_session.is_none());
        assert_eq!(snapshot.max_cached, 3);
        assert!(snapshot.global_overlay_hidden);
    }

    #[test]
    fn mount_failure_restores_the_previous_view_if_still_cached() {
        let mut pool = PluginViewPool::default();
        let alpha = activate(&mut pool, "alpha", "one", None);
        let url = Url::parse(&format!("{BASE}/plugin-ui/beta/index.html")).unwrap();
        let result = pool.activate("beta".into(), url, rect(100.), None, |_, _, _| {
            Err("native mount failed".into())
        });
        assert!(result.is_err());
        assert_eq!(pool.snapshot().active_plugin_id.as_deref(), Some("alpha"));
        assert!(alpha.visible.get());
    }

    #[test]
    fn plugin_ids_require_the_full_label_safe_pattern() {
        for id in ["ab", "a1-b_c", &"a".repeat(64)] {
            assert!(validate_plugin_id(id).is_ok(), "{id}");
        }
        for id in [
            "",
            "a",
            "Ab",
            "1a",
            "a/ab",
            "a.ab",
            "a\\b",
            "a\n",
            "aé",
            &"a".repeat(65),
        ] {
            assert!(validate_plugin_id(id).is_err(), "{id:?}");
        }
    }

    #[test]
    fn mount_and_navigation_confine_urls_to_the_active_plugin_origin_and_path() {
        let url = format!("{BASE}/plugin-ui/alpha/nested/index.html#child=123");
        let (_, base) = validate_url("alpha", &url, BASE).unwrap();
        let prefix = plugin_prefix("alpha");
        let same_plugin =
            Url::parse(&format!("{BASE}/plugin-ui/alpha/next.html?q=one#section")).unwrap();
        assert!(url_is_confined(&same_plugin, &base, &prefix));

        for invalid in [
            format!("{BASE}/plugin-ui/other/index.html"),
            format!("{BASE}/plugin-ui/alpha-other/index.html"),
            format!("{BASE}/plugin-ui/alpha/../other/index.html"),
            format!("{BASE}/plugin-ui/alpha/%2e%2e/other/index.html"),
            format!("{BASE}/plugin-ui/alpha/%2f../other/index.html"),
            format!("{BASE}/plugin-ui/alpha/%5c../other/index.html"),
            format!("{BASE}/api/v1/plugins/alpha/ping"),
            "http://127.0.0.1:49153/plugin-ui/alpha/index.html".into(),
            "http://localhost:49152/plugin-ui/alpha/index.html".into(),
            "https://127.0.0.1:49152/plugin-ui/alpha/index.html".into(),
            "http://user@127.0.0.1:49152/plugin-ui/alpha/index.html".into(),
            "file:///plugin-ui/alpha/index.html".into(),
            "data:text/html,example".into(),
        ] {
            assert!(validate_url("alpha", &invalid, BASE).is_err(), "{invalid}");
            assert!(
                !url_is_confined(&Url::parse(&invalid).unwrap(), &base, &prefix),
                "{invalid}"
            );
        }
    }
}
