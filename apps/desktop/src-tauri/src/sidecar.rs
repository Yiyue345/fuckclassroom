use crate::{
    event_hub::EventHub,
    runtime_bootstrap::{BootstrapPhase, BootstrapStatus, LaunchSpec, RuntimePlan},
};
use rand::{rngs::OsRng, RngCore};
use serde::{Deserialize, Serialize};
use std::{
    collections::VecDeque,
    ffi::OsString,
    fs,
    io::{self, Read},
    path::Path,
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter, EventTarget};
use uuid::Uuid;

const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(15);
const STARTUP_POLL: Duration = Duration::from_millis(40);
const LIVENESS_POLL: Duration = Duration::from_millis(500);
const STDERR_CAPACITY: usize = 8 * 1024;

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SidecarConfig {
    pub base_url: String,
    pub session_token: String,
    pub session_id: Uuid,
}

#[derive(Deserialize)]
struct Handshake {
    port: u16,
    pid: u32,
    session_id: Uuid,
}

struct SidecarProcess {
    process: Process,
    stderr: StderrTail,
}

struct ManagerState {
    status: BootstrapStatus,
    active: Option<SidecarProcess>,
    generation: u64,
    started_generation: u64,
    stopped: bool,
}

pub struct SidecarManager {
    state: Mutex<ManagerState>,
    bootstrap: Mutex<()>,
    hub: Arc<EventHub>,
    bridge_url: String,
    bridge_token: String,
}

pub fn random_token() -> io::Result<String> {
    let mut bytes = [0; 32];
    OsRng.try_fill_bytes(&mut bytes).map_err(io::Error::other)?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

impl SidecarManager {
    pub fn new(hub: Arc<EventHub>, bridge_url: String, bridge_token: String) -> Self {
        Self {
            state: Mutex::new(ManagerState {
                status: BootstrapStatus::checking(),
                active: None,
                generation: 0,
                started_generation: 0,
                stopped: false,
            }),
            bootstrap: Mutex::new(()),
            hub,
            bridge_url,
            bridge_token,
        }
    }

    pub fn status(&self) -> BootstrapStatus {
        self.state.lock().expect("sidecar manager lock").status.clone()
    }

    pub fn config(&self) -> Result<SidecarConfig, String> {
        self.status().sidecar.ok_or_else(|| "Sidecar is not ready yet".into())
    }

    pub fn start_async(self: &Arc<Self>, app: AppHandle) -> BootstrapStatus {
        self.begin(app, false)
    }

    pub fn restart_async(self: &Arc<Self>, app: AppHandle) -> BootstrapStatus {
        self.begin(app, true)
    }

    fn begin(self: &Arc<Self>, app: AppHandle, restart: bool) -> BootstrapStatus {
        let mut state = self.state.lock().expect("sidecar manager lock");
        if state.stopped
            || (state.generation != 0 && (!restart || state.started_generation != state.generation))
        {
            return state.status.clone();
        }
        state.generation += 1;
        let generation = state.generation;
        state.status = BootstrapStatus::checking();
        self.hub.clear_session();
        emit_status(&app, &state.status);
        let manager = self.clone();
        let worker_app = app.clone();
        if let Err(error) = thread::Builder::new().name("fc-sidecar".into()).spawn(move || {
            if let Err(error) = manager.run(&worker_app, generation) {
                manager.fail(&worker_app, generation, error);
            }
        }) {
            state.started_generation = generation;
            self.set_failure(&app, &mut state, error);
        }
        state.status.clone()
    }

    pub fn shutdown(&self) {
        let mut state = self.state.lock().expect("sidecar manager lock");
        state.stopped = true;
        state.status.sidecar = None;
        state.active.take();
        self.hub.clear_session();
    }

    fn current(&self, generation: u64) -> io::Result<std::sync::MutexGuard<'_, ManagerState>> {
        let state = self.state.lock().expect("sidecar manager lock");
        if state.stopped || state.generation != generation {
            Err(io::Error::new(io::ErrorKind::Interrupted, "Bootstrap stopped"))
        } else {
            Ok(state)
        }
    }

    fn run(&self, app: &AppHandle, generation: u64) -> io::Result<()> {
        {
            // A cancelled provisioning command drops its process before another
            // bootstrap can modify the same environment.
            let _bootstrap = self.bootstrap.lock().expect("bootstrap lock");
            self.bootstrap(app, generation)?;
        }
        self.monitor(generation)
    }

    fn bootstrap(&self, app: &AppHandle, generation: u64) -> io::Result<()> {
        {
            let mut state = self.current(generation)?;
            state.started_generation = generation;
            state.active.take();
        }
        let plan = RuntimePlan::resolve(app)?;
        {
            let mut state = self.current(generation)?;
            state.status.runtime_mode = plan.runtime_mode.into();
            state.status.app_root = plan.paths.app_root.to_string_lossy().into_owned();
            state.status.logs_dir = plan.paths.logs_dir.to_string_lossy().into_owned();
            state.status.data_dir = plan.paths.data_dir.to_string_lossy().into_owned();
            emit_status(app, &state.status);
        }

        let spec = plan.prepare(
            |progress, message| {
                let mut state = self.current(generation)?;
                transition(app, &mut state, BootstrapPhase::ProvisioningEnv, progress, message);
                Ok(())
            },
            || self.current(generation).is_ok(),
        )?;

        {
            let mut state = self.current(generation)?;
            state.status.runtime_mode = spec.runtime_mode.into();
            state.status.logs_dir = spec.paths.logs_dir.to_string_lossy().into_owned();
            state.status.python_executable = Some(spec.python_executable.to_string_lossy().into_owned());
            state.status.uv_path = spec.uv_path.as_ref().map(|path| path.to_string_lossy().into_owned());
            transition(app, &mut state, BootstrapPhase::StartingSidecar, 85, "正在启动本地服务…");
        }
        self.launch(app, generation, spec)
    }

    fn launch(&self, app: &AppHandle, generation: u64, spec: LaunchSpec) -> io::Result<()> {
        let handshake_dir = tempfile::Builder::new().prefix("fc-sidecar-").tempdir()?;
        let handshake_path = handshake_dir.path().join("handshake.json");
        let session_token = random_token()?;
        let mut variables: Vec<_> = spec.env_vars.iter().map(|(key, val)| (*key, val.as_str())).collect();
        variables.extend([
            ("FC_SESSION_TOKEN", session_token.as_str()),
            ("FC_HOST_BRIDGE_URL", self.bridge_url.as_str()),
            ("FC_HOST_BRIDGE_TOKEN", self.bridge_token.as_str()),
        ]);
        let args = [
            "-m".into(),
            spec.module.into(),
            "--handshake-file".into(),
            handshake_path.as_os_str().into(),
        ];
        {
            let mut state = self.current(generation)?;
            let mut process = Process::spawn(&spec.python_executable, &args, &spec.cwd, &variables, None)
                .map_err(|error| io::Error::new(error.kind(), format!("Could not launch {}: {error}", spec.python_executable.display())))?;
            let stderr = StderrTail::capture(process.take_stderr())?;
            state.active = Some(SidecarProcess { process, stderr });
        }

        let deadline = Instant::now() + HANDSHAKE_TIMEOUT;
        loop {
            {
                let mut state = self.current(generation)?;
                let process = active_process(&mut state)?;
                if let Some((_, status)) = process.exit_status()? {
                    return Err(io::Error::other(format!("Python exited before the Sidecar handshake ({status})")));
                }
                match fs::read(&handshake_path) {
                    Ok(bytes) => {
                        let handshake: Handshake = serde_json::from_slice(&bytes)
                            .map_err(|error| io::Error::other(format!("Invalid Sidecar handshake JSON: {error}")))?;
                        if handshake.port == 0
                            || handshake.session_id.get_version_num() != 4
                            || !process.owns_pid(handshake.pid)?
                        {
                            return Err(io::Error::other("Invalid Sidecar handshake"));
                        }
                        self.hub.set_session(handshake.session_id);
                        state.status.sidecar = Some(SidecarConfig {
                            base_url: format!("http://127.0.0.1:{}", handshake.port),
                            session_token,
                            session_id: handshake.session_id,
                        });
                        transition(app, &mut state, BootstrapPhase::Ready, 100, "本地服务已就绪");
                        return Ok(());
                    }
                    Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                    Err(error) => return Err(error),
                }
            }
            if Instant::now() >= deadline {
                return Err(io::Error::new(io::ErrorKind::TimedOut, "Sidecar handshake did not arrive within 15 seconds"));
            }
            thread::sleep(STARTUP_POLL);
        }
    }

    fn monitor(&self, generation: u64) -> io::Result<()> {
        loop {
            thread::sleep(LIVENESS_POLL);
            let mut state = self.current(generation)?;
            if let Some((_, status)) = active_process(&mut state)?.exit_status()? {
                return Err(io::Error::other(format!("Sidecar exited unexpectedly ({status})")));
            }
        }
    }

    fn fail(&self, app: &AppHandle, generation: u64, error: io::Error) {
        if let Ok(mut state) = self.current(generation) {
            self.set_failure(app, &mut state, error);
        }
    }

    fn set_failure(&self, app: &AppHandle, state: &mut ManagerState, error: io::Error) {
        state.status.detail = state.active.take().and_then(|SidecarProcess { process, stderr }| {
            drop(process);
            stderr.text().map(|text| text.replace(&self.bridge_token, "[redacted]"))
        });
        state.status.error = Some(error.to_string());
        state.status.sidecar = None;
        self.hub.clear_session();
        let progress = state.status.progress;
        transition(app, state, BootstrapPhase::Failed, progress, "本地服务启动或运行失败");
    }
}

fn active_process(state: &mut ManagerState) -> io::Result<&mut Process> {
    state.active.as_mut().map(|active| &mut active.process)
        .ok_or_else(|| io::Error::other("Sidecar process is missing"))
}

fn emit_status(app: &AppHandle, status: &BootstrapStatus) {
    let _ = app.emit_to(EventTarget::webview("main"), "fc://bootstrap", status);
}

fn transition(app: &AppHandle, state: &mut ManagerState, phase: BootstrapPhase, progress: u8, message: &str) {
    state.status.phase = phase;
    state.status.progress = progress;
    state.status.message = message.into();
    emit_status(app, &state.status);
}

struct StderrTail {
    bytes: Arc<Mutex<VecDeque<u8>>>,
    finished: Option<mpsc::Receiver<()>>,
}

impl StderrTail {
    fn capture<R: Read + Send + 'static>(reader: Option<R>) -> io::Result<Self> {
        let bytes = Arc::new(Mutex::new(VecDeque::with_capacity(STDERR_CAPACITY)));
        let finished = if let Some(mut reader) = reader {
            let buffer = bytes.clone();
            let (done, finished) = mpsc::channel();
            thread::Builder::new().name("fc-stderr".into()).spawn(move || {
                let mut chunk = [0; 1024];
                loop {
                    match reader.read(&mut chunk) {
                        Ok(0) => break,
                        Ok(count) => {
                            let mut buffer = buffer.lock().expect("stderr lock");
                            let overflow = (buffer.len() + count).saturating_sub(STDERR_CAPACITY);
                            buffer.drain(..overflow);
                            buffer.extend(&chunk[..count]);
                        }
                        Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                        Err(_) => break,
                    }
                }
                let _ = done.send(());
            })?;
            Some(finished)
        } else {
            None
        };
        Ok(Self { bytes, finished })
    }

    fn text(&self) -> Option<String> {
        if let Some(finished) = &self.finished {
            let _ = finished.recv_timeout(Duration::from_millis(100));
        }
        let bytes = self.bytes.lock().expect("stderr lock").iter().copied().collect::<Vec<_>>();
        let text = String::from_utf8_lossy(&bytes);
        let text = text.trim();
        (!text.is_empty()).then(|| text.to_owned())
    }
}

pub fn run_bootstrap_command(
    executable: &Path,
    args: &[OsString],
    cwd: &Path,
    variables: &[(&str, &str)],
    running: impl Fn() -> bool,
) -> io::Result<()> {
    if !running() {
        return Err(io::Error::new(io::ErrorKind::Interrupted, "Bootstrap stopped"));
    }
    let mut process = Process::spawn(executable, args, cwd, variables, None)?;
    let stderr = StderrTail::capture(process.take_stderr())?;
    while running() {
        if let Some((success, status)) = process.exit_status()? {
            if success {
                return Ok(());
            }
            drop(process);
            let message = stderr.text().map_or_else(|| status.clone(), |tail| format!("{status}\n{tail}"));
            return Err(io::Error::other(message));
        }

        thread::sleep(STARTUP_POLL);
    }
    Err(io::Error::new(io::ErrorKind::Interrupted, "Bootstrap stopped"))
}

#[cfg(windows)]
use crate::windows_job::Process;

#[cfg(not(windows))]
struct Process(std::process::Child);

#[cfg(not(windows))]
impl Process {
    fn spawn(
        executable: &Path,
        args: &[OsString],
        cwd: &Path,
        variables: &[(&str, &str)],
        stderr_log: Option<&Path>,
    ) -> io::Result<Self> {
        let mut command = std::process::Command::new(executable);
        command
            .args(args)
            .current_dir(cwd)
            .envs(variables.iter().copied())
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(match stderr_log {
                Some(path) => std::fs::OpenOptions::new().create(true).append(true).open(path)?.into(),
                None => std::process::Stdio::piped(),
            });
        #[cfg(target_os = "linux")]
        {
            use std::os::unix::process::CommandExt;
            let parent = std::process::id() as libc::pid_t;
            command.process_group(0);
            // Verify the parent again after installing the signal to close the
            // race with termination before this pre-exec hook.
            unsafe {
                command.pre_exec(move || {
                    if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL) != 0 {
                        return Err(io::Error::last_os_error());
                    }
                    if libc::getppid() != parent {
                        return Err(io::Error::from_raw_os_error(libc::ECHILD));
                    }
                    Ok(())
                });
            }
        }
        command.spawn().map(Self)
    }

    fn take_stderr(&mut self) -> Option<std::process::ChildStderr> {
        self.0.stderr.take()
    }

    fn exit_status(&mut self) -> io::Result<Option<(bool, String)>> {
        Ok(self.0.try_wait()?.map(|status| (status.success(), status.to_string())))
    }

    fn owns_pid(&self, pid: u32) -> io::Result<bool> {
        Ok(pid == self.0.id())
    }
}

#[cfg(not(windows))]
impl Drop for Process {
    fn drop(&mut self) {
        #[cfg(target_os = "linux")]
        {
            // Workers can outlive their group leader.
            unsafe { libc::kill(-(self.0.id() as libc::pid_t), libc::SIGKILL) };
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;

    #[test]
    fn drop_kills_workers_after_the_group_leader_exits() {
        use std::io::BufRead;

        let mut process = Process::spawn(
            Path::new("/bin/sh"),
            &["-c".into(), "sleep 30 & echo ready >&2".into()],
            Path::new("/"),
            &[],
            None,
        )
        .unwrap();
        let pid = process.0.id() as libc::pid_t;
        assert!(process.0.wait().unwrap().success());
        let mut stderr = std::io::BufReader::new(process.take_stderr().unwrap());
        let mut ready = String::new();
        stderr.read_line(&mut ready).unwrap();
        assert_eq!(ready.trim(), "ready");

        drop(process);
        let (send, receive) = std::sync::mpsc::channel();
        let reader = std::thread::spawn(move || {
            let _ = send.send(stderr.read_to_end(&mut Vec::new()));
        });
        let result = receive.recv_timeout(Duration::from_secs(3));
        if result.is_err() {
            unsafe { libc::kill(-pid, libc::SIGKILL) };
        }
        reader.join().unwrap();
        assert_eq!(result.unwrap().unwrap(), 0);
    }
}
