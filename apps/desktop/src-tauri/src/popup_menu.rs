use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use tauri::{
    menu::{CheckMenuItemBuilder, Menu, MenuEvent, MenuItemBuilder, PredefinedMenuItem},
    AppHandle, Emitter, LogicalPosition, Manager,
};
use uuid::Uuid;

const POPUP_PREFIX: &str = "fc-popup:";
const MAX_ITEMS: usize = 64;
// Match the logical window coordinate range accepted by the plugin WebView commands.
const MAX_COORDINATE: f64 = 16_384.0;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PopupMenuItem {
    id: String,
    label: String,
    #[serde(default = "enabled_by_default")]
    enabled: bool,
    checked: Option<bool>,
    #[serde(default)]
    separator: bool,
}

fn enabled_by_default() -> bool {
    true
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct PopupMenuSelection<'a> {
    id: &'a str,
}

fn validate_items(items: &[PopupMenuItem]) -> Result<(), String> {
    if items.len() > MAX_ITEMS {
        return Err(format!("Popup menu accepts at most {MAX_ITEMS} items"));
    }
    let mut ids = HashSet::new();
    for item in items.iter().filter(|item| !item.separator) {
        let id = item.id.trim();
        if id.is_empty() {
            return Err("Popup menu item ID cannot be empty".into());
        }
        if !ids.insert(id) {
            return Err("Popup menu item IDs must be unique".into());
        }
    }
    Ok(())
}

fn validate_position(
    x: Option<f64>,
    y: Option<f64>,
) -> Result<Option<LogicalPosition<f64>>, String> {
    if [x, y]
        .into_iter()
        .flatten()
        .any(|coord| !(0.0..=MAX_COORDINATE).contains(&coord))
    {
        return Err("Popup menu coordinates must be finite and between 0 and 16384".into());
    }
    Ok(x.zip(y).map(|(x, y)| LogicalPosition::new(x, y)))
}

fn encode_id(nonce: Uuid, id: &str) -> String {
    format!("{POPUP_PREFIX}{}:{id}", nonce.simple())
}

fn decode_id(id: &str) -> Option<&str> {
    let (nonce, item_id) = id.strip_prefix(POPUP_PREFIX)?.split_once(':')?;
    if nonce.len() == 32 && Uuid::try_parse(nonce).is_ok() && !item_id.trim().is_empty() {
        Some(item_id)
    } else {
        None
    }
}

pub(crate) fn on_menu_event(app: &AppHandle, event: MenuEvent) {
    if let Some(id) = decode_id(event.id().as_ref()) {
        let _ = app.emit_to(
            "main",
            "fc://popup-menu-selected",
            PopupMenuSelection { id },
        );
    }
}

pub(crate) fn show(
    app: &AppHandle,
    items: Vec<PopupMenuItem>,
    x: Option<f64>,
    y: Option<f64>,
) -> Result<(), String> {
    validate_items(&items)?;
    let position = validate_position(x, y)?;
    let window = app.get_window("main").ok_or("Main window is unavailable")?;
    let nonce = Uuid::new_v4();
    let show = || -> tauri::Result<()> {
        let menu = Menu::new(app)?;
        for item in items {
            if item.separator {
                menu.append(&PredefinedMenuItem::separator(app)?)?;
                continue;
            }
            let id = encode_id(nonce, item.id.trim());
            if let Some(checked) = item.checked {
                menu.append(
                    &CheckMenuItemBuilder::with_id(id, item.label)
                        .enabled(item.enabled)
                        .checked(checked)
                        .build(app)?,
                )?;
            } else {
                menu.append(
                    &MenuItemBuilder::with_id(id, item.label)
                        .enabled(item.enabled)
                        .build(app)?,
                )?;
            }
        }
        match position {
            Some(position) => window.popup_menu_at(&menu, position),
            None => window.popup_menu(&menu),
        }
    };
    show().map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn item(id: &str, separator: bool) -> PopupMenuItem {
        serde_json::from_value(json!({ "id": id, "label": "", "separator": separator })).unwrap()
    }

    #[test]
    fn menu_item_defaults_and_checked_values() {
        let item: PopupMenuItem =
            serde_json::from_value(json!({ "id": "copy", "label": "复制" })).unwrap();
        assert!(item.enabled);
        assert!(!item.separator);
        assert_eq!(item.checked, None);
        let unchecked: PopupMenuItem = serde_json::from_value(json!({
            "id": "mute", "label": "静音", "enabled": false, "checked": false
        }))
        .unwrap();
        assert!(!unchecked.enabled);
        assert_eq!(unchecked.checked, Some(false));
    }

    #[test]
    fn validates_count_and_non_separator_ids() {
        let mut items: Vec<_> = (0..64).map(|id| item(&id.to_string(), false)).collect();
        assert!(validate_items(&items).is_ok());
        items.push(item("", true));
        assert!(validate_items(&items).is_err());
        assert!(validate_items(&[item("", true), item("  ", true)]).is_ok());
        assert!(validate_items(&[item("", false)]).is_err());
        assert!(validate_items(&[item(" \t\n", false)]).is_err());
        assert!(validate_items(&[item(" copy", false), item("copy ", false)]).is_err());
    }

    #[test]
    fn encoded_ids_round_trip_without_colliding_with_popups_or_tray() {
        let first = Uuid::from_u128(1);
        let second = Uuid::from_u128(2);
        for id in ["show", "hide", "restart", "quit", "设置:打开:菜单"] {
            let internal = encode_id(first, id);
            assert_ne!(internal, id);
            assert_ne!(internal, encode_id(second, id));
            assert_eq!(decode_id(&internal), Some(id));
            assert_eq!(decode_id(id), None);
        }
        assert_eq!(decode_id("fc-popup:invalid:show"), None);
        assert_eq!(decode_id(&encode_id(first, "")), None);
        assert_eq!(decode_id(&encode_id(first, " \t")), None);
    }

    #[test]
    fn validates_all_supplied_coordinates_and_falls_back_to_cursor() {
        assert_eq!(validate_position(None, None).unwrap(), None);
        assert_eq!(validate_position(Some(20.5), None).unwrap(), None);
        assert_eq!(validate_position(None, Some(0.0)).unwrap(), None);
        assert_eq!(
            validate_position(Some(0.0), Some(MAX_COORDINATE)).unwrap(),
            Some(LogicalPosition::new(0.0, MAX_COORDINATE))
        );
        for invalid in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, -0.1, 16_384.1] {
            assert!(validate_position(Some(invalid), None).is_err());
            assert!(validate_position(Some(5.0), Some(invalid)).is_err());
        }
    }
}
