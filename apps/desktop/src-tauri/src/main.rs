#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod commands;
mod event_hub;
mod host_bridge;
mod sidecar;
#[cfg(windows)]
mod windows_job;

use std::sync::Arc;
use tauri::{Manager, RunEvent};

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let hub = Arc::new(event_hub::EventHub::default());
            let bridge_token = sidecar::random_token()?;
            let bridge = tauri::async_runtime::block_on(host_bridge::start(
                app.handle().clone(),
                hub.clone(),
                bridge_token.clone(),
            ))?;
            let sidecar = sidecar::Sidecar::start(&bridge.url, &bridge_token)?;
            hub.set_session(sidecar.config.session_id);
            app.manage(hub);
            app.manage(bridge);
            app.manage(sidecar);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_sidecar_config,
            commands::privileged_host_probe,
            commands::subscribe_event_channel,
            commands::get_event_snapshot,
            commands::mount_plugin_child_webview,
            commands::resize_plugin_child_webview,
            commands::set_plugin_child_webview_visible,
            commands::unmount_plugin_child_webview,
        ])
        .build(tauri::generate_context!())
        .expect("could not start the Phase 0 lab")
        .run(|app, event| {
            if matches!(event, RunEvent::Exit) {
                if let Some(sidecar) = app.try_state::<sidecar::Sidecar>() {
                    sidecar.shutdown();
                }
                if let Some(bridge) = app.try_state::<host_bridge::HostBridge>() {
                    bridge.stop();
                }
            }
        });
}
