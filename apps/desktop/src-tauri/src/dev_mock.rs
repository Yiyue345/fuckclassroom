#![cfg(debug_assertions)]

use serde::Serialize;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{State, Webview};

const DEFAULT_MOCK_PORT: u16 = 18765;

#[derive(Default)]
pub struct DevMockManager {
    child: Mutex<Option<ManagedMockProcess>>,
}

struct ManagedMockProcess {
    child: Child,
    port: u16,
}

impl DevMockManager {
    pub fn shutdown(&self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut proc) = guard.take() {
                let _ = proc.child.kill();
                let _ = proc.child.wait();
            }
        }
    }
}

impl Drop for DevMockManager {
    fn drop(&mut self) {
        self.shutdown();
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct DevMockServerStatus {
    pub running: bool,
    pub managed: bool,
    pub url: String,
    pub port: u16,
    pub pid: Option<u32>,
    pub detail: String,
}

fn require_main(webview: &Webview) -> Result<(), String> {
    if webview.label() == "main" {
        Ok(())
    } else {
        Err("Command requires the main AppShell webview".into())
    }
}

fn workspace_root() -> Result<PathBuf, String> {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(3)
        .map(Path::to_path_buf)
        .ok_or_else(|| "Unable to resolve workspace root".into())
}

fn probe_health(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(350)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let request = format!(
        "GET /__mock/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 512];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let text = String::from_utf8_lossy(&buf[..n]);
            text.starts_with("HTTP/1.1 200") && text.contains("fc-mock-academic-server")
        }
        _ => false,
    }
}

fn binary_name() -> &'static str {
    if cfg!(windows) {
        "fc-mock-academic-server.exe"
    } else {
        "fc-mock-academic-server"
    }
}

fn ensure_mock_binary(workspace: &Path) -> Result<PathBuf, String> {
    let name = binary_name();
    let release_bin = workspace.join("target").join("release").join(name);
    if release_bin.is_file() {
        return Ok(release_bin);
    }
    let debug_bin = workspace.join("target").join("debug").join(name);
    if debug_bin.is_file() {
        return Ok(debug_bin);
    }
    let mut build = Command::new("cargo");
    build
        .args(["build", "-p", "fc-mock-academic-server"])
        .current_dir(workspace)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        build.creation_flags(CREATE_NO_WINDOW);
    }
    let output = build
        .output()
        .map_err(|err| format!("无法调用 cargo 构建模拟后端：{err}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("构建 Rust 模拟后端失败：{}", stderr.trim()));
    }
    if debug_bin.is_file() {
        Ok(debug_bin)
    } else {
        Err("构建完成但未找到 fc-mock-academic-server 可执行文件".into())
    }
}

fn clean_exited(guard: &mut Option<ManagedMockProcess>) {
    if let Some(proc) = guard.as_mut() {
        if matches!(proc.child.try_wait(), Ok(Some(_))) {
            *guard = None;
        }
    }
}

#[tauri::command]
pub fn get_dev_mock_server_status(
    webview: Webview,
    manager: State<'_, DevMockManager>,
    port: Option<u16>,
) -> Result<DevMockServerStatus, String> {
    require_main(&webview)?;
    let target_port = port.unwrap_or(DEFAULT_MOCK_PORT);
    let mut guard = manager.child.lock().map_err(|_| "Mock manager lock failed")?;
    clean_exited(&mut guard);

    if let Some(proc) = guard.as_ref() {
        let running = probe_health(proc.port);
        return Ok(DevMockServerStatus {
            running,
            managed: true,
            url: format!("http://127.0.0.1:{}", proc.port),
            port: proc.port,
            pid: Some(proc.child.id()),
            detail: if running {
                "本地 Rust 模拟后端运行中（由开发宿主托管）".into()
            } else {
                "托管进程已启动但健康检查暂未就绪".into()
            },
        });
    }

    let external_running = probe_health(target_port);
    Ok(DevMockServerStatus {
        running: external_running,
        managed: false,
        url: format!("http://127.0.0.1:{target_port}"),
        port: target_port,
        pid: None,
        detail: if external_running {
            "检测到外部运行的 Rust 模拟后端".into()
        } else {
            "模拟后端未启动".into()
        },
    })
}

#[tauri::command]
pub async fn start_dev_mock_server(
    webview: Webview,
    manager: State<'_, DevMockManager>,
    port: Option<u16>,
) -> Result<DevMockServerStatus, String> {
    require_main(&webview)?;
    let target_port = port.unwrap_or(DEFAULT_MOCK_PORT);
    if target_port < 1024 {
        return Err("模拟后端端口必须在 1024–65535 之间".into());
    }

    {
        let mut guard = manager.child.lock().map_err(|_| "Mock manager lock failed")?;
        clean_exited(&mut guard);
        if let Some(proc) = guard.as_ref() {
            if proc.port == target_port && probe_health(proc.port) {
                return Ok(DevMockServerStatus {
                    running: true,
                    managed: true,
                    url: format!("http://127.0.0.1:{}", proc.port),
                    port: proc.port,
                    pid: Some(proc.child.id()),
                    detail: "本地 Rust 模拟后端已在运行".into(),
                });
            }
            if let Some(mut old) = guard.take() {
                let _ = old.child.kill();
                let _ = old.child.wait();
            }
        }
    }

    if probe_health(target_port) {
        return Ok(DevMockServerStatus {
            running: true,
            managed: false,
            url: format!("http://127.0.0.1:{target_port}"),
            port: target_port,
            pid: None,
            detail: "已连接到外部运行的模拟后端".into(),
        });
    }

    let workspace = workspace_root()?;
    let bin_path = tauri::async_runtime::spawn_blocking(move || ensure_mock_binary(&workspace))
        .await
        .map_err(|err| format!("构建任务异常：{err}"))??;

    let mut cmd = Command::new(&bin_path);
    cmd.args(["--host", "127.0.0.1", "--port", &target_port.to_string()])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|err| format!("无法启动模拟后端 ({}): {err}", bin_path.display()))?;
    let pid = child.id();

    let deadline = Instant::now() + Duration::from_secs(6);
    let mut ready = false;
    while Instant::now() < deadline {
        if probe_health(target_port) {
            ready = true;
            break;
        }
        if matches!(child.try_wait(), Ok(Some(_))) {
            break;
        }
        std::thread::sleep(Duration::from_millis(60));
    }

    if !ready {
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("模拟后端未能在端口 {target_port} 就绪，请检查端口占用"));
    }

    {
        let mut guard = manager.child.lock().map_err(|_| "Mock manager lock failed")?;
        *guard = Some(ManagedMockProcess {
            child,
            port: target_port,
        });
    }

    Ok(DevMockServerStatus {
        running: true,
        managed: true,
        url: format!("http://127.0.0.1:{target_port}"),
        port: target_port,
        pid: Some(pid),
        detail: "本地 Rust 模拟后端已启动".into(),
    })
}

#[tauri::command]
pub fn stop_dev_mock_server(
    webview: Webview,
    manager: State<'_, DevMockManager>,
    port: Option<u16>,
) -> Result<DevMockServerStatus, String> {
    require_main(&webview)?;
    let target_port = port.unwrap_or(DEFAULT_MOCK_PORT);
    manager.shutdown();
    let external_running = probe_health(target_port);
    Ok(DevMockServerStatus {
        running: external_running,
        managed: false,
        url: format!("http://127.0.0.1:{target_port}"),
        port: target_port,
        pid: None,
        detail: if external_running {
            "已停止托管进程（检测到外部模拟进程仍在运行）".into()
        } else {
            "模拟后端已停止".into()
        },
    })
}
