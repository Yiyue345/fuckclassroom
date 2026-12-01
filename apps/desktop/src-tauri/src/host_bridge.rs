use crate::event_hub::{EventEnvelope, EventHub};
use std::{io, sync::Arc, time::Duration};
use tauri::AppHandle;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::Semaphore,
    time::timeout,
};

const MAX_HEADERS: usize = 8 * 1024;
const MAX_BODY: usize = 16 * 1024;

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
    let connections = Arc::new(Semaphore::new(16));
    let listener = tauri::async_runtime::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            let Ok(permit) = connections.clone().try_acquire_owned() else {
                continue;
            };
            let (app, hub, token) = (app.clone(), hub.clone(), token.clone());
            tauri::async_runtime::spawn(async move {
                let _permit = permit;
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
    });
    Ok(HostBridge { url, listener })
}

async fn read_event(stream: &mut TcpStream, token: &str) -> Result<EventEnvelope, &'static str> {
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
    candidate.len() == token.len()
        && candidate
            .bytes()
            .zip(token.bytes())
            .fold(0, |diff, (a, b)| diff | (a ^ b))
            == 0
}
