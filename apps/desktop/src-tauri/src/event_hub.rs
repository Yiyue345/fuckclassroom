use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::{
    collections::{HashMap, VecDeque},
    sync::Mutex,
    time::{Duration, Instant},
};
use tauri::{ipc::Channel, AppHandle, Emitter, Manager};
use tauri_plugin_notification::NotificationExt;
use uuid::Uuid;

const CAPACITY: usize = 256;
const PROGRESS_INTERVAL: Duration = Duration::from_millis(80);

#[derive(Clone, Deserialize, Serialize)]
pub struct EventEnvelope {
    schema_version: u8,
    session_id: Uuid,
    sequence: u64,
    source: EventSource,
    runtime_generation: u64,
    #[serde(rename = "type")]
    kind: String,
    task_id: Option<String>,
    timestamp: String,
    payload: Map<String, Value>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum EventSource {
    TaskManager,
    PluginRuntime,
    Host,
}

impl EventEnvelope {
    fn is_stream(&self) -> bool {
        matches!(self.kind.as_str(), "task.progress" | "task.log")
    }

    fn is_urgent_progress(&self) -> bool {
        self.payload.get("cancel_requested") == Some(&Value::Bool(true))
            || matches!(self.payload.get("progress").and_then(Value::as_f64), Some(0.0 | 100.0))
    }

    fn text(&self, key: &str) -> Option<&str> {
        self.payload.get(key).and_then(Value::as_str).filter(|text| !text.is_empty())
    }
}

#[derive(Default)]
pub struct EventHub {
    state: Mutex<EventState>,
}

#[derive(Default)]
struct EventState {
    session_id: Option<Uuid>,
    last_sequence: u64,
    recent: VecDeque<EventEnvelope>,
    progress: HashMap<String, ProgressSlot>,
    channel: Option<Channel<EventEnvelope>>,
}

struct ProgressSlot {
    sent_at: Instant,
    pending: Option<EventEnvelope>,
}

impl EventHub {
    pub fn set_session(&self, session_id: Uuid) {
        self.state.lock().expect("event hub lock").reset(Some(session_id));
    }

    pub fn clear_session(&self) {
        self.state.lock().expect("event hub lock").reset(None);
    }

    pub fn subscribe(&self, channel: Channel<EventEnvelope>) {
        self.state.lock().expect("event hub lock").channel = Some(channel);
    }

    pub fn snapshot(&self) -> Vec<EventEnvelope> {
        self.state.lock().expect("event hub lock").recent.iter().cloned().collect()
    }

    pub fn publish(&self, app: &AppHandle, envelope: EventEnvelope) -> bool {
        let mut state = self.state.lock().expect("event hub lock");
        let Some(events) = state.accept(envelope, Instant::now()) else {
            return false;
        };
        for event in events {
            state.deliver(app, event);
        }
        true
    }

    pub fn flush(&self, app: &AppHandle) {
        let mut state = self.state.lock().expect("event hub lock");
        for event in state.due(Instant::now()) {
            state.deliver(app, event);
        }
    }
}

impl EventState {
    fn reset(&mut self, session: Option<Uuid>) {
        self.session_id = session;
        self.last_sequence = 0;
        self.recent.clear();
        self.progress.clear();
    }

    fn accept(&mut self, envelope: EventEnvelope, now: Instant) -> Option<Vec<EventEnvelope>> {
        if envelope.schema_version != 1
            || Some(envelope.session_id) != self.session_id
            || envelope.sequence <= self.last_sequence
        {
            return None;
        }
        self.last_sequence = envelope.sequence;
        let mut deliver = Vec::new();
        if let Some(task_id) = envelope.task_id.as_ref() {
            if envelope.kind == "task.progress" {
                let urgent = envelope.is_urgent_progress();
                if let Some(slot) = self.progress.get_mut(task_id) {
                    if !urgent && now.duration_since(slot.sent_at) < PROGRESS_INTERVAL {
                        slot.pending = Some(envelope);
                        return Some(deliver);
                    }
                }
                self.progress.insert(task_id.clone(), ProgressSlot { sent_at: now, pending: None });
            } else if let Some(slot) = self.progress.get_mut(task_id) {
                if let Some(pending) = slot.pending.take() {
                    slot.sent_at = now;
                    deliver.push(pending);
                }
                if matches!(envelope.kind.as_str(), "task.completed" | "task.failed" | "task.cancelled") {
                    self.progress.remove(task_id);
                }
            }
        }
        deliver.push(envelope);
        Some(deliver)
    }

    fn due(&mut self, now: Instant) -> Vec<EventEnvelope> {
        let mut events = Vec::new();
        self.progress.retain(|_, slot| {
            if now.duration_since(slot.sent_at) < PROGRESS_INTERVAL {
                return true;
            }
            if let Some(pending) = slot.pending.take() {
                events.push(pending);
                slot.sent_at = now;
                true
            } else {
                false
            }
        });
        events.sort_unstable_by_key(|event| event.sequence);
        events
    }

    fn record(&mut self, envelope: EventEnvelope) {
        // A task's coalesced progress can be delivered after a newer event for
        // another task. Snapshots retain the most recent sequence numbers.
        let index = self.recent.partition_point(|event| event.sequence < envelope.sequence);
        self.recent.insert(index, envelope);
        if self.recent.len() > CAPACITY {
            self.recent.pop_front();
        }
    }

    fn deliver(&mut self, app: &AppHandle, envelope: EventEnvelope) {
        self.record(envelope.clone());
        if !envelope.is_stream() {
            let _ = app.emit("fc://event", &envelope);
        }
        notify_terminal(app, &envelope);
        if let Some(channel) = &self.channel {
            if channel.send(envelope).is_err() {
                self.channel = None;
            }
        }
    }
}

fn notify_terminal(app: &AppHandle, event: &EventEnvelope) {
    let status = match event.kind.as_str() {
        "task.completed" => "任务已完成",
        "task.failed" => "任务失败",
        _ => return,
    };
    let title = event.text("title").unwrap_or("FuckClassroom").to_owned();
    let body = event.text("message").or_else(|| event.text("error")).unwrap_or(status).to_owned();
    let requested = event.payload.get("notify") == Some(&Value::Bool(true));
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        let hidden = handle.get_webview_window("main").is_some_and(|window| {
            matches!(window.is_visible(), Ok(false)) || window.is_minimized().unwrap_or(false)
        });
        if requested || hidden {
            let _ = handle.notification().builder().title(title).body(body).show();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn envelope(session: Uuid, sequence: u64, kind: &str, task: Option<&str>, progress: u8) -> EventEnvelope {
        serde_json::from_value(json!({
            "schema_version": 1,
            "session_id": session,
            "sequence": sequence,
            "source": "host",
            "runtime_generation": 1,
            "type": kind,
            "task_id": task,
            "timestamp": "2026-12-01T10:00:00.000Z",
            "payload": { "progress": progress }
        })).unwrap()
    }

    #[test]
    fn accepts_string_and_null_task_ids_and_rejects_invalid_envelopes() {
        let session = Uuid::new_v4();
        let now = Instant::now();
        let mut state = EventState::default();
        state.reset(Some(session));
        let task = "0123456789abcdef0123456789abcdef";
        let event = envelope(session, 1, "task.created", Some(task), 0);
        assert_eq!(event.task_id.as_deref(), Some(task));
        assert!(state.accept(event.clone(), now).is_some());
        assert!(state.accept(event, now).is_none());
        let mut invalid = serde_json::to_value(envelope(session, 2, "task.progress", None, 50)).unwrap();
        invalid["task_id"] = json!(42);
        assert!(serde_json::from_value::<EventEnvelope>(invalid).is_err());
        let event = envelope(session, 2, "runtime.reloaded", None, 0);
        assert!(event.task_id.is_none());
        assert!(state.accept(event, now).is_some());
        assert!(state.accept(envelope(Uuid::new_v4(), 3, "task.created", None, 0), now).is_none());
        let mut bad_version = envelope(session, 3, "task.created", None, 0);
        bad_version.schema_version = 2;
        assert!(state.accept(bad_version, now).is_none());
    }

    #[test]
    fn coalesces_progress_per_task_and_flushes_before_terminal_events() {
        let session = Uuid::new_v4();
        let mut state = EventState::default();
        state.reset(Some(session));
        let now = Instant::now();
        let accept = |state: &mut EventState, sequence, kind, progress, elapsed| {
            state.accept(envelope(session, sequence, kind, Some("task-a"), progress), now + Duration::from_millis(elapsed)).unwrap()
        };
        assert_eq!(accept(&mut state, 1, "task.progress", 5, 0)[0].sequence, 1);
        assert!(accept(&mut state, 2, "task.progress", 6, 1).is_empty());
        assert!(accept(&mut state, 3, "task.progress", 7, 2).is_empty());
        assert!(state.due(now + Duration::from_millis(79)).is_empty());
        assert_eq!(state.due(now + PROGRESS_INTERVAL)[0].sequence, 3);
        assert!(accept(&mut state, 4, "task.progress", 8, 81).is_empty());
        let other = envelope(session, 5, "task.progress", Some("task-b"), 5);
        assert_eq!(state.accept(other, now + Duration::from_millis(82)).unwrap()[0].sequence, 5);
        let delivered = accept(&mut state, 6, "task.completed", 100, 83);
        assert_eq!(delivered.iter().map(|event| event.sequence).collect::<Vec<_>>(), [4, 6]);
        assert!(state.due(now + Duration::from_millis(200)).is_empty());

        assert_eq!(accept(&mut state, 7, "task.progress", 0, 201)[0].sequence, 7);
        assert!(accept(&mut state, 8, "task.progress", 80, 202).is_empty());
        assert_eq!(accept(&mut state, 9, "task.progress", 100, 203)[0].sequence, 9);
        assert!(accept(&mut state, 10, "task.progress", 95, 204).is_empty());
        assert_eq!(accept(&mut state, 11, "task.progress", 0, 205)[0].sequence, 11);
        let mut cancel = envelope(session, 12, "task.progress", Some("task-a"), 92);
        cancel.payload.insert("cancel_requested".into(), Value::Bool(true));
        assert_eq!(state.accept(cancel, now + Duration::from_millis(206)).unwrap()[0].sequence, 12);
    }

    #[test]
    fn snapshot_orders_delayed_progress_and_keeps_latest_256_sequences() {
        let session = Uuid::new_v4();
        let mut state = EventState::default();
        for sequence in 2..=257 {
            state.record(envelope(session, sequence, "task.log", None, 0));
        }
        state.record(envelope(session, 1, "task.progress", Some("task-a"), 50));
        state.record(envelope(session, 259, "task.completed", None, 100));
        state.record(envelope(session, 258, "task.progress", Some("task-b"), 50));
        assert_eq!(state.recent.iter().map(|event| event.sequence).collect::<Vec<_>>(), (4..=259).collect::<Vec<_>>());
        state.reset(Some(Uuid::new_v4()));
        assert!(state.recent.is_empty());
    }
}
