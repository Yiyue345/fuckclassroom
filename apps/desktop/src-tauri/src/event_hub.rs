use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::{collections::VecDeque, sync::Mutex};
use tauri::{ipc::Channel, AppHandle, Emitter};
use uuid::Uuid;

const CAPACITY: usize = 256;

#[derive(Clone, Deserialize, Serialize)]
pub struct EventEnvelope {
    schema_version: u8,
    session_id: Uuid,
    sequence: u64,
    source: EventSource,
    runtime_generation: u64,
    #[serde(rename = "type")]
    kind: String,
    task_id: Option<Uuid>,
    timestamp: String,
    payload: Map<String, Value>,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum EventSource {
    TaskManager,
    PluginRuntime,
}

#[derive(Default)]
pub struct EventHub {
    state: Mutex<EventState>,
}

#[derive(Default)]
struct EventState {
    session_id: Option<Uuid>,
    recent: VecDeque<EventEnvelope>,
    // The lab has one trusted frontend. A fresh registration replaces a
    // disconnected one after an AppShell refresh.
    channel: Option<Channel<EventEnvelope>>,
}

impl EventHub {
    pub fn set_session(&self, session_id: Uuid) {
        let mut state = self.state.lock().expect("event hub lock");
        state.session_id = Some(session_id);
        state.recent.clear();
    }

    pub fn subscribe(&self, channel: Channel<EventEnvelope>) {
        self.state.lock().expect("event hub lock").channel = Some(channel);
    }

    pub fn snapshot(&self) -> Vec<EventEnvelope> {
        self.state
            .lock()
            .expect("event hub lock")
            .recent
            .iter()
            .cloned()
            .collect()
    }

    pub fn publish(&self, app: &AppHandle, envelope: EventEnvelope) -> bool {
        let mut state = self.state.lock().expect("event hub lock");
        let last_sequence = state.recent.back().map_or(0, |event| event.sequence);
        if envelope.schema_version != 1
            || Some(envelope.session_id) != state.session_id
            || envelope.sequence <= last_sequence
        {
            return false;
        }
        if state.recent.len() == CAPACITY {
            state.recent.pop_front();
        }
        state.recent.push_back(envelope.clone());
        let _ = app.emit("fc://event", &envelope);
        if let Some(channel) = &state.channel {
            if channel.send(envelope).is_err() {
                state.channel = None;
            }
        }
        true
    }
}
