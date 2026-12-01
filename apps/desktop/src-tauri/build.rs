fn main() {
    const COMMANDS: &[&str] = &[
        "get_sidecar_config",
        "privileged_host_probe",
        "subscribe_event_channel",
        "get_event_snapshot",
        "mount_plugin_child_webview",
        "resize_plugin_child_webview",
        "set_plugin_child_webview_visible",
        "unmount_plugin_child_webview",
    ];
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(COMMANDS)),
    )
    .expect("failed to build the desktop lab");
}
