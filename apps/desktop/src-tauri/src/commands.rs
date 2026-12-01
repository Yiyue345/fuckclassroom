use crate::{
    event_hub::{EventEnvelope, EventHub},
    sidecar::{Sidecar, SidecarConfig},
};
use serde::Serialize;
use std::sync::Arc;
use tauri::{
    ipc::Channel, webview::NewWindowResponse, AppHandle, LogicalPosition, LogicalSize, Manager,
    Rect, State, Url, Webview, WebviewBuilder, WebviewUrl,
};

const CHILD: &str = "plugin-sandbox-hello";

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
    sidecar: State<'_, Sidecar>,
) -> Result<SidecarConfig, String> {
    require_main(&webview)?;
    Ok(sidecar.config.clone())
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
    sidecar: State<'_, Sidecar>,
    url: String,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
) -> Result<(), String> {
    require_main(&webview)?;
    let url = plugin_url(&url, &sidecar.config.base_url)?;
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
    if let Some(child) = app.get_webview(CHILD) {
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
    if let Some(child) = app.get_webview(CHILD) {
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
    if let Some(child) = app.get_webview(CHILD) {
        child.close().map_err(|error| error.to_string())?;
    }
    Ok(())
}
