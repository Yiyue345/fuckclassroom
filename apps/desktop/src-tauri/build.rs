fn main() {
    const COMMANDS: &[&str] = &[
        "get_sidecar_config",
        "get_bootstrap_status",
        "restart_sidecar",
        "get_tray_behavior",
        "set_tray_behavior",
        "send_test_notification",
        "open_managed_dir",
        "quit_app",
        "privileged_host_probe",
        "subscribe_event_channel",
        "get_event_snapshot",
        "mount_plugin_child_webview",
        "resize_plugin_child_webview",
        "set_plugin_child_webview_visible",
        "unmount_plugin_child_webview",
        "mount_or_activate_plugin_webview",
        "resize_active_plugin_webview",
        "set_plugin_webview_keep_alive",
        "set_all_plugin_webviews_visible",
        "close_plugin_webview",
        "list_plugin_webviews",
        "set_plugin_view_cache_limit",
        "show_native_popup_menu",
        "get_updater_status",
        "check_app_update",
        "download_app_update",
        "install_app_update",
        "close_all_plugin_webviews",
        "open_external_url",
    ];
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to build the desktop host");
}
