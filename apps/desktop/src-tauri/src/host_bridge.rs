use crate::event_hub::{EventEnvelope, EventHub};
use std::{io, sync::Arc, time::Duration};
use subtle::ConstantTimeEq;
use tauri::AppHandle;
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
    task::JoinSet,
    time::{interval, timeout, MissedTickBehavior},
};

const MAX_HEADERS: usize = 8 * 1024;
const MAX_BODY: usize = 64 * 1024;

pub struct HostBridge {
    pub url: String,
    listener: tauri::async_runtime::JoinHandle<()>,
}

impl HostBridge {
    pub fn stop(&self) {
        self.listener.abort();
    }
}

impl Drop for HostBridge {
    fn drop(&mut self) {
        self.stop();
    }
}

pub async fn start(app: AppHandle, hub: Arc<EventHub>, token: String) -> io::Result<HostBridge> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await?;
    let url = format!("http://{}/events", listener.local_addr()?);
    let token: Arc<str> = token.into();
    let listener = tauri::async_runtime::spawn(async move {
        let mut tick = interval(Duration::from_millis(20));
        tick.set_missed_tick_behavior(MissedTickBehavior::Skip);
        let mut connections = JoinSet::new();
        loop {
            tokio::select! {
                _ = tick.tick() => hub.flush(&app),
                _ = connections.join_next(), if !connections.is_empty() => {}
                accepted = listener.accept() => {
                    let Ok((mut stream, _)) = accepted else { break };
                    if connections.len() >= 16 {
                        continue;
                    }
                    let (app, hub, token) = (app.clone(), hub.clone(), token.clone());
                    connections.spawn(async move {
                        let _ = timeout(Duration::from_secs(2), async {
                            let status = match read_event(&mut stream, &token).await {
                                Ok(event) => {
                                    if hub.publish(&app, event) {
                                        "204 No Content"
                                    } else {
                                        "409 Conflict"
                                    }
                                }
                                Err(status) => status,
                            };
                            let response = format!(
                                "HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                            );
                            stream.write_all(response.as_bytes()).await
                        })
                        .await;
                    });
                }
            }
        }
    });
    Ok(HostBridge { url, listener })
}

async fn read_event(stream: &mut (impl AsyncRead + Unpin), token: &str) -> Result<EventEnvelope, &'static str> {
    const BAD_REQUEST: &str = "400 Bad Request";
    let mut request = Vec::new();
    let mut chunk = [0; 1024];
    let header_end = loop {
        let size = stream.read(&mut chunk).await.map_err(|_| BAD_REQUEST)?;
        if size == 0 {
            return Err(BAD_REQUEST);
        }
        request.extend_from_slice(&chunk[..size]);
        if let Some(index) = request.windows(4).position(|bytes| bytes == b"\r\n\r\n") {
            if index > MAX_HEADERS {
                return Err("431 Request Header Fields Too Large");
            }
            break index;
        }
        if request.len() > MAX_HEADERS + 3 {
            return Err("431 Request Header Fields Too Large");
        }
    };
    let header = std::str::from_utf8(&request[..header_end]).map_err(|_| BAD_REQUEST)?;
    let mut lines = header.split("\r\n");
    if lines.next() != Some("POST /events HTTP/1.1") {
        return Err("404 Not Found");
    }
    let mut bridge_token = None;
    let mut body_length = None;
    for line in lines {
        let (name, value) = line.split_once(':').ok_or(BAD_REQUEST)?;
        let value = value.trim();
        if name.eq_ignore_ascii_case("X-FC-Host-Bridge-Token") {
            if bridge_token.replace(value).is_some() {
                return Err(BAD_REQUEST);
            }
        } else if name.eq_ignore_ascii_case("Content-Length") {
            let length = value.parse::<usize>().map_err(|_| BAD_REQUEST)?;
            if body_length.replace(length).is_some() {
                return Err(BAD_REQUEST);
            }
        } else if name.eq_ignore_ascii_case("Transfer-Encoding") {
            return Err(BAD_REQUEST);
        }
    }
    if !bridge_token.is_some_and(|candidate| same_token(candidate, token)) {
        return Err("403 Forbidden");
    }
    let body_length = body_length.ok_or("411 Length Required")?;
    if body_length > MAX_BODY {
        return Err("413 Content Too Large");
    }
    let mut body = request.split_off(header_end + 4);
    if body.len() > body_length {
        return Err(BAD_REQUEST);
    }
    let received = body.len();
    body.resize(body_length, 0);
    stream
        .read_exact(&mut body[received..])
        .await
        .map_err(|_| BAD_REQUEST)?;
    serde_json::from_slice(&body).map_err(|_| BAD_REQUEST)
}

fn same_token(candidate: &str, token: &str) -> bool {
    bool::from(candidate.as_bytes().ct_eq(token.as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use uuid::Uuid;

    const TOKEN: &str = "1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef";

    #[test]
    fn accepts_equal_tokens_and_rejects_mismatches_at_each_byte() {
        assert!(same_token(TOKEN, TOKEN));
        assert!(!same_token("1", TOKEN));
        for offset in 0..TOKEN.len() {
            let mut changed = TOKEN.as_bytes().to_vec();
            changed[offset] = b'x';
            assert!(!same_token(std::str::from_utf8(&changed).unwrap(), TOKEN));
        }
    }

    fn request(body: &[u8], token: &str) -> Vec<u8> {
        let mut request = format!(
            "POST /events HTTP/1.1\r\nX-FC-Host-Bridge-Token: {token}\r\nContent-Length: {}\r\n\r\n",
            body.len()
        ).into_bytes();
        request.extend_from_slice(body);
        request
    }

    #[test]
    fn parses_events_at_the_body_limit_and_rejects_invalid_tokens() {
        let runtime = tokio::runtime::Builder::new_current_thread().build().unwrap();
        runtime.block_on(async {
            let mut body = serde_json::to_vec(&json!({
                "schema_version": 1,
                "session_id": Uuid::new_v4(),
                "sequence": 1,
                "source": "task_manager",
                "runtime_generation": 1,
                "type": "task.progress",
                "task_id": "0123456789abcdef0123456789abcdef",
                "timestamp": "2026-12-01T10:00:00.000Z",
                "payload": { "progress": 5 }
            })).unwrap();
            body.resize(64 * 1024, b' ');
            assert!(read_event(&mut request(&body, TOKEN).as_slice(), TOKEN).await.is_ok());
            body.push(b' ');
            assert!(matches!(
                read_event(&mut request(&body, TOKEN).as_slice(), TOKEN).await,
                Err("413 Content Too Large")
            ));
            assert!(matches!(
                read_event(&mut request(&[], &"f".repeat(64)).as_slice(), TOKEN).await,
                Err("403 Forbidden")
            ));
        });
    }
}
