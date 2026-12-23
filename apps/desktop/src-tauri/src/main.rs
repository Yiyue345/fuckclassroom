#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod commands;
#[cfg(debug_assertions)]
mod dev_mock;
mod event_hub;
mod host_bridge;
mod plugin_views;
mod popup_menu;
mod runtime_bootstrap;
mod sidecar;
mod tray;
mod updater;
#[cfg(windows)]
mod windows_job;

use sidecar::SidecarManager;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use tauri::{AppHandle, Manager, RunEvent, WindowEvent};

pub struct AppBehavior {
    pub minimize_to_tray_on_close: AtomicBool,
    pub quitting: AtomicBool,
}

impl Default for AppBehavior {
    fn default() -> Self {
        Self {
            minimize_to_tray_on_close: AtomicBool::new(true),
            quitting: AtomicBool::new(false),
        }
    }
}

fn stop_host(app: &AppHandle) {
    #[cfg(debug_assertions)]
    if let Some(mock) = app.try_state::<dev_mock::DevMockManager>() {
        mock.shutdown();
    }
    if let Some(sidecar) = app.try_state::<Arc<SidecarManager>>() {
        sidecar.shutdown();
    }
    if let Some(bridge) = app.try_state::<host_bridge::HostBridge>() {
        bridge.stop();
    }
}

pub fn quit(app: &AppHandle) {
    app.state::<AppBehavior>().quitting.store(true, Ordering::Relaxed);
    stop_host(app);
    app.exit(0);
}

#[tauri::command]
fn is_dev_build() -> bool {
    cfg!(debug_assertions)
}

#[tauri::command]
fn sync_mica(window: tauri::Window, dark: bool) -> bool {
    #[cfg(windows)]
    return window_vibrancy::apply_mica(&window, Some(dark)).is_ok();

    #[cfg(not(windows))]
    {
        let _ = (window, dark);
        false
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            tray::show_main(app);
        }))
        .plugin(tauri_plugin_notification::init())
        .setup(|app| {
            let updater_settings = updater::UpdaterSettings::from_app(app.handle());
            if updater_settings.is_some() {
                app.handle()
                    .plugin(tauri_plugin_updater::Builder::new().build())?;
            }
            app.manage(updater::UpdaterState::new(
                app.package_info().version.to_string(),
                updater_settings,
            ));
            app.manage(AppBehavior::default());
            #[cfg(debug_assertions)]
            app.manage(dev_mock::DevMockManager::default());
            app.manage(Mutex::new(plugin_views::PluginViewPool::<tauri::Webview>::default()));
            tray::install(app.handle())?;
            let hub = Arc::new(event_hub::EventHub::default());
            let bridge_token = sidecar::random_token()?;
            let bridge = tauri::async_runtime::block_on(host_bridge::start(
                app.handle().clone(),
                hub.clone(),
                bridge_token.clone(),
            ))?;
            let sidecar = Arc::new(SidecarManager::new(hub.clone(), bridge.url.clone(), bridge_token));
            app.manage(hub);
            app.manage(bridge);
            app.manage(sidecar.clone());
            sidecar.start_async(app.handle().clone());
            Ok(())
        })
        .on_menu_event(popup_menu::on_menu_event)
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if window.label() == "main" {
                    let Some(behavior) = window.try_state::<AppBehavior>() else { return };
                    if !behavior.quitting.load(Ordering::Relaxed)
                        && behavior.minimize_to_tray_on_close.load(Ordering::Relaxed)
                    {
                        api.prevent_close();
                        let _ = window.hide();
                    }
                }
            }
        })
        .invoke_handler({
            #[cfg(debug_assertions)]
            {
                tauri::generate_handler![
                    is_dev_build,
                    sync_mica,
                    commands::get_sidecar_config,
                    commands::privileged_host_probe,
                    commands::subscribe_event_channel,
                    commands::get_event_snapshot,
                    commands::mount_plugin_child_webview,
                    commands::resize_plugin_child_webview,
                    commands::set_plugin_child_webview_visible,
                    commands::unmount_plugin_child_webview,
                    commands::mount_or_activate_plugin_webview,
                    commands::resize_active_plugin_webview,
                    commands::set_plugin_webview_keep_alive,
                    commands::set_all_plugin_webviews_visible,
                    commands::close_plugin_webview,
                    commands::list_plugin_webviews,
                    commands::set_plugin_view_cache_limit,
                    commands::show_native_popup_menu,
                    commands::get_updater_status,
                    commands::check_app_update,
                    commands::download_app_update,
                    commands::install_app_update,
                    commands::close_all_plugin_webviews,
                    commands::open_external_url,
                    commands::get_bootstrap_status,
                    commands::restart_sidecar,
                    commands::get_tray_behavior,
                    commands::set_tray_behavior,
                    commands::send_test_notification,
                    commands::open_managed_dir,
                    commands::quit_app,
                    dev_mock::get_dev_mock_server_status,
                    dev_mock::start_dev_mock_server,
                    dev_mock::stop_dev_mock_server,
                ]
            }
            #[cfg(not(debug_assertions))]
            {
                tauri::generate_handler![
                    is_dev_build,
                    sync_mica,
                    commands::get_sidecar_config,
                    commands::privileged_host_probe,
                    commands::subscribe_event_channel,
                    commands::get_event_snapshot,
                    commands::mount_plugin_child_webview,
                    commands::resize_plugin_child_webview,
                    commands::set_plugin_child_webview_visible,
                    commands::unmount_plugin_child_webview,
                    commands::mount_or_activate_plugin_webview,
                    commands::resize_active_plugin_webview,
                    commands::set_plugin_webview_keep_alive,
                    commands::set_all_plugin_webviews_visible,
                    commands::close_plugin_webview,
                    commands::list_plugin_webviews,
                    commands::set_plugin_view_cache_limit,
                    commands::show_native_popup_menu,
                    commands::get_updater_status,
                    commands::check_app_update,
                    commands::download_app_update,
                    commands::install_app_update,
                    commands::close_all_plugin_webviews,
                    commands::open_external_url,
                    commands::get_bootstrap_status,
                    commands::restart_sidecar,
                    commands::get_tray_behavior,
                    commands::set_tray_behavior,
                    commands::send_test_notification,
                    commands::open_managed_dir,
                    commands::quit_app,
                ]
            }
        })
        .build(tauri::generate_context!())
        .expect("could not start the FuckClassroom desktop host")
        .run(|app, event| {
            if matches!(event, RunEvent::Exit) {
                stop_host(app);
            }
        });
}
