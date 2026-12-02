use crate::{
    event_hub::{EventEnvelope, EventHub},
    plugin_views::{with_plugin_views, PluginViewPool, PluginViewPoolSnapshot},
    runtime_bootstrap::{BootstrapStatus, RuntimePlan},
    sidecar::{SidecarConfig, SidecarManager},
    AppBehavior,
};
use serde::Serialize;
use std::sync::{atomic::Ordering, Arc, Mutex};
use tauri::{
    ipc::Channel, webview::NewWindowResponse, AppHandle, LogicalPosition, LogicalSize, Manager,
    Rect, State, Url, Webview, WebviewBuilder, WebviewUrl,
};

use tauri_plugin_notification::NotificationExt;

const CHILD: &str = "plugin-sandbox-hello";

fn phase0_child(app: &AppHandle) -> Result<Option<Webview>, String> {
    let state = app.state::<Mutex<PluginViewPool>>();
    let pool = state.try_lock().map_err(|_| "Plugin WebView pool is unavailable")?;
    // A plugin named `hello` uses the same native label as the Phase 0 lab.
    Ok(if pool.contains("hello") { None } else { app.get_webview(CHILD) })
}

fn require_main(webview: &Webview) -> Result<(), String> {
    if webview.label() == "main" {
        Ok(())
    } else {
        Err("Command requires the main AppShell webview".into())
    }
}

#[tauri::command]
pub fn get_sidecar_config(
    webview: Webview,
    sidecar: State<'_, Arc<SidecarManager>>,
) -> Result<SidecarConfig, String> {
    require_main(&webview)?;
    sidecar.config()
}

#[derive(Serialize)]
pub struct HostProbe {
    ok: bool,
    secret: &'static str,
}

#[tauri::command]
pub fn privileged_host_probe(webview: Webview) -> Result<HostProbe, String> {
    require_main(&webview)?;
    Ok(HostProbe {
        ok: true,
        secret: "HOST_ONLY_CAPABILITY",
    })
}

#[tauri::command]
pub fn subscribe_event_channel(
    webview: Webview,
    hub: State<'_, Arc<EventHub>>,
    on_event: Channel<EventEnvelope>,
) -> Result<(), String> {
    require_main(&webview)?;
    hub.subscribe(on_event);
    Ok(())
}

#[tauri::command]
pub fn get_event_snapshot(
    webview: Webview,
    hub: State<'_, Arc<EventHub>>,
) -> Result<Vec<EventEnvelope>, String> {
    require_main(&webview)?;
    Ok(hub.snapshot())
}

fn bounds(x: f64, y: f64, width: f64, height: f64) -> Result<Rect, String> {
    if ![x, y, width, height]
        .iter()
        .all(|number| number.is_finite())
        || !(0.0..=16_384.0).contains(&x)
        || !(0.0..=16_384.0).contains(&y)
        || !(1.0..=16_384.0).contains(&width)
        || !(1.0..=16_384.0).contains(&height)
    {
        return Err("Invalid child WebView bounds".into());
    }
    Ok(Rect {
        position: LogicalPosition::new(x, y).into(),
        size: LogicalSize::new(width, height).into(),
    })
}

fn plugin_url(url: &str, base_url: &str) -> Result<Url, String> {
    let url = Url::parse(url).map_err(|error| error.to_string())?;
    let base = Url::parse(base_url).map_err(|error| error.to_string())?;
    let ticket = url
        .fragment()
        .and_then(|value| value.strip_prefix("child="));
    let path = url.path().strip_prefix("/plugin-ui/hello-desktop/");
    if url.origin() != base.origin()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || !path.is_some_and(|path| {
            path.ends_with(".html")
                && path.split('/').all(|part| {
                    part.as_bytes()
                        .first()
                        .is_some_and(u8::is_ascii_alphanumeric)
                        && part
                            .bytes()
                            .all(|byte| byte.is_ascii_alphanumeric() || b"-_.".contains(&byte))
                })
        })
        || !ticket.is_some_and(|ticket| {
            ticket.len() == 64 && ticket.bytes().all(|byte| byte.is_ascii_hexdigit())
        })
    {
        return Err("Child WebView URL is outside the Hello plugin entry".into());
    }
    Ok(url)
}

#[tauri::command]
pub async fn mount_plugin_child_webview(
    app: AppHandle,
    webview: Webview,
    sidecar: State<'_, Arc<SidecarManager>>,
    url: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    require_main(&webview)?;
    let url = plugin_url(&url, &sidecar.config()?.base_url)?;
    let rect = bounds(x, y, width, height)?;
    if app.get_webview(CHILD).is_some() {
        return Err("Close the existing plugin WebView before mounting another".into());
    }
    let main = app.get_window("main").ok_or("Main window is unavailable")?;
    let initial = url.clone();
    let builder = WebviewBuilder::new(CHILD, WebviewUrl::External(url))
        .on_navigation(move |target| target == &initial)
        .on_new_window(|_, _| NewWindowResponse::Deny)
        .focused(false);
    main.add_child(builder, rect.position, rect.size)
        .map_err(|error| error.to_string())?;
    Ok(())
}

#[tauri::command]
pub fn resize_plugin_child_webview(
    app: AppHandle,
    webview: Webview,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    require_main(&webview)?;
    if let Some(child) = phase0_child(&app)? {
        child
            .set_bounds(bounds(x, y, width, height)?)
            .map_err(|error| error.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub fn set_plugin_child_webview_visible(
    app: AppHandle,
    webview: Webview,
    visible: bool,
) -> Result<(), String> {
    require_main(&webview)?;
    if let Some(child) = phase0_child(&app)? {
        if visible {
            child.show().map_err(|error| error.to_string())?;
        } else {
            child.hide().map_err(|error| error.to_string())?;
        }
    }
    Ok(())
}

#[tauri::command]
pub fn unmount_plugin_child_webview(app: AppHandle, webview: Webview) -> Result<(), String> {
    require_main(&webview)?;
    if let Some(child) = phase0_child(&app)? {
        child.close().map_err(|error| error.to_string())?;
    }
    Ok(())
}

#[tauri::command]
pub async fn mount_or_activate_plugin_webview(
    app: AppHandle,
    webview: Webview,
    plugin_id: String,
    url: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    keep_alive: Option<bool>,
) -> Result<PluginViewPoolSnapshot, String> {
    require_main(&webview)?;
    let rect = bounds(x, y, width, height)?;
    with_plugin_views(app, move |app, pool| {
        let sidecar = app.state::<Arc<SidecarManager>>().inner().clone();
        pool.mount(app, sidecar, plugin_id, &url, rect, keep_alive)
    }).await
}

#[tauri::command]
pub async fn resize_active_plugin_webview(
    app: AppHandle,
    webview: Webview,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    require_main(&webview)?;
    let rect = bounds(x, y, width, height)?;
    with_plugin_views(app, move |_, pool| pool.resize_active(rect)).await
}

#[tauri::command]
pub async fn set_plugin_webview_keep_alive(
    app: AppHandle,
    webview: Webview,
    plugin_id: String,
    keep_alive: bool,
) -> Result<(), String> {
    require_main(&webview)?;
    with_plugin_views(app, move |_, pool| pool.set_keep_alive(&plugin_id, keep_alive)).await
}

#[tauri::command]
pub async fn set_all_plugin_webviews_visible(
    app: AppHandle,
    webview: Webview,
    visible: bool,
) -> Result<(), String> {
    require_main(&webview)?;
    with_plugin_views(app, move |_, pool| pool.set_visible(visible)).await
}

#[tauri::command]
pub async fn close_plugin_webview(
    app: AppHandle,
    webview: Webview,
    plugin_id: String,
) -> Result<(), String> {
    require_main(&webview)?;
    with_plugin_views(app, move |_, pool| pool.close(&plugin_id)).await
}

#[tauri::command]
pub async fn list_plugin_webviews(
    app: AppHandle,
    webview: Webview,
) -> Result<PluginViewPoolSnapshot, String> {
    require_main(&webview)?;
    with_plugin_views(app, |_, pool| Ok(pool.snapshot())).await
}

#[tauri::command]
pub async fn set_plugin_view_cache_limit(
    app: AppHandle,
    webview: Webview,
    max_cached: usize,
) -> Result<PluginViewPoolSnapshot, String> {
    require_main(&webview)?;
    with_plugin_views(app, move |_, pool| pool.set_limit(max_cached)).await
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TrayBehavior {
    minimize_to_tray_on_close: bool,
}

#[derive(Serialize)]
pub struct OkResponse {
    ok: bool,
}

#[tauri::command]
pub fn get_bootstrap_status(
    webview: Webview,
    sidecar: State<'_, Arc<SidecarManager>>,
) -> Result<BootstrapStatus, String> {
    require_main(&webview)?;
    Ok(sidecar.status())
}

#[tauri::command]
pub async fn restart_sidecar(
    app: AppHandle,
    webview: Webview,
) -> Result<BootstrapStatus, String> {
    require_main(&webview)?;
    with_plugin_views(app, |app, pool| {
        pool.close_all()?;
        Ok(app.state::<Arc<SidecarManager>>().inner().restart_async(app.clone()))
    }).await
}

#[tauri::command]
pub fn get_tray_behavior(
    webview: Webview,
    behavior: State<'_, AppBehavior>,
) -> Result<TrayBehavior, String> {
    require_main(&webview)?;
    Ok(TrayBehavior {
        minimize_to_tray_on_close: behavior.minimize_to_tray_on_close.load(Ordering::Relaxed),
    })
}

#[tauri::command]
pub fn set_tray_behavior(
    webview: Webview,
    behavior: State<'_, AppBehavior>,
    minimize_to_tray_on_close: bool,
) -> Result<TrayBehavior, String> {
    require_main(&webview)?;
    behavior.minimize_to_tray_on_close.store(minimize_to_tray_on_close, Ordering::Relaxed);
    Ok(TrayBehavior { minimize_to_tray_on_close })
}

#[tauri::command]
pub fn send_test_notification(
    app: AppHandle,
    webview: Webview,
    title: Option<String>,
    body: Option<String>,
) -> Result<OkResponse, String> {
    require_main(&webview)?;
    app.notification()
        .builder()
        .title(title.unwrap_or_else(|| "FuckClassroom".into()))
        .body(body.unwrap_or_else(|| "桌面通知测试".into()))
        .show()
        .map_err(|error| error.to_string())?;
    Ok(OkResponse { ok: true })
}

#[tauri::command]
pub async fn open_managed_dir(
    app: AppHandle,
    webview: Webview,
    kind: String,
) -> Result<OkResponse, String> {
    require_main(&webview)?;
    tauri::async_runtime::spawn_blocking(move || {
        let plan = RuntimePlan::resolve(&app).map_err(|error| error.to_string())?;
        let path = plan.paths.openable(&kind).ok_or("Unknown managed directory")?;
        std::fs::create_dir_all(path).map_err(|error| error.to_string())?;

        #[cfg(windows)]
        let explorer = "explorer.exe";
        #[cfg(target_os = "macos")]
        let explorer = "open";
        #[cfg(all(not(windows), not(target_os = "macos")))]
        let explorer = "xdg-open";

        let mut child = std::process::Command::new(explorer)
            .arg(path)
            .spawn()
            .map_err(|error| error.to_string())?;
        tauri::async_runtime::spawn_blocking(move || {
            let _ = child.wait();
        });
        Ok(OkResponse { ok: true })
    })
    .await
    .map_err(|error| error.to_string())?
}

#[tauri::command]
pub fn quit_app(app: AppHandle, webview: Webview) -> Result<(), String> {
    require_main(&webview)?;
    crate::quit(&app);
    Ok(())
}
