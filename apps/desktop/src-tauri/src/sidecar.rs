use rand::{rngs::OsRng, RngCore};
use serde::{Deserialize, Serialize};
use std::{
    env, fs, io,
    path::{Path, PathBuf},
    sync::Mutex,
    thread,
    time::{Duration, Instant},
};
use uuid::Uuid;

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

pub struct Sidecar {
    pub config: SidecarConfig,
    process: Mutex<Option<Process>>,
}

pub fn random_token() -> io::Result<String> {
    let mut bytes = [0; 32];
    OsRng.try_fill_bytes(&mut bytes).map_err(io::Error::other)?;
    Ok(bytes.iter().map(|byte| format!("{byte:02x}")).collect())
}

impl Sidecar {
    pub fn start(bridge_url: &str, bridge_token: &str) -> io::Result<Self> {
        let workspace = fs::canonicalize(Path::new(env!("CARGO_MANIFEST_DIR")).join("../../.."))?;
        let executable = env::var_os("FC_PYTHON_EXE")
            .map(PathBuf::from)
            .map(|path| {
                if path.is_relative() && path.components().count() > 1 {
                    workspace.join(path)
                } else {
                    path
                }
            })
            .unwrap_or_else(|| default_python(&workspace));
        let handshake_dir = HandshakeDir::create()?;
        let handshake_path = handshake_dir.0.join("handshake.json");
        let session_token = random_token()?;
        let variables = [
            ("FC_SESSION_TOKEN", session_token.as_str()),
            ("FC_HOST_BRIDGE_URL", bridge_url),
            ("FC_HOST_BRIDGE_TOKEN", bridge_token),
        ];
        let mut process = Process::spawn(&executable, &workspace, &handshake_path, &variables)?;
        let deadline = Instant::now() + Duration::from_secs(15);
        let handshake = loop {
            if !process.is_running()? {
                return Err(io::Error::other(
                    "Python exited before the Sidecar handshake",
                ));
            }
            match fs::read(&handshake_path) {
                Ok(data) => {
                    let handshake: Handshake = serde_json::from_slice(&data)?;
                    if handshake.port == 0
                        || handshake.session_id.get_version_num() != 4
                        || !process.owns_pid(handshake.pid)?
                    {
                        return Err(io::Error::other("invalid Sidecar handshake"));
                    }
                    break handshake;
                }
                Err(error) if error.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(error),
            }
            if Instant::now() >= deadline {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "Sidecar handshake did not arrive within 15 seconds",
                ));
            }
            thread::sleep(Duration::from_millis(40));
        };
        Ok(Self {
            config: SidecarConfig {
                base_url: format!("http://127.0.0.1:{}", handshake.port),
                session_token,
                session_id: handshake.session_id,
            },
            process: Mutex::new(Some(process)),
        })
    }

    pub fn shutdown(&self) {
        self.process.lock().expect("sidecar process lock").take();
    }
}

fn default_python(workspace: &Path) -> PathBuf {
    let venv = workspace.join(if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    });
    if venv.is_file() {
        venv
    } else {
        PathBuf::from(if cfg!(windows) {
            "python.exe"
        } else {
            "python"
        })
    }
}

struct HandshakeDir(PathBuf);

impl HandshakeDir {
    fn create() -> io::Result<Self> {
        let path = env::temp_dir().join(format!("fc-phase0-{}", Uuid::new_v4()));
        #[cfg_attr(not(unix), allow(unused_mut))]
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&path)?;
        Ok(Self(path))
    }
}

impl Drop for HandshakeDir {
    fn drop(&mut self) {
        let _ = fs::remove_file(self.0.join("handshake.json"));
        let _ = fs::remove_dir(&self.0);
    }
}

#[cfg(windows)]
use crate::windows_job::Process;

#[cfg(not(windows))]
struct Process(std::process::Child);

#[cfg(not(windows))]
impl Process {
    fn spawn(
        executable: &Path,
        workspace: &Path,
        handshake: &Path,
        variables: &[(&str, &str)],
    ) -> io::Result<Self> {
        let mut command = std::process::Command::new(executable);
        command
            .args(["-m", "fuckclassroom.desktop_sidecar", "--handshake-file"])
            .arg(handshake)
            .current_dir(workspace)
            .envs(variables.iter().copied())
            .stdin(std::process::Stdio::null());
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

    fn is_running(&mut self) -> io::Result<bool> {
        Ok(self.0.try_wait()?.is_none())
    }

    fn owns_pid(&self, pid: u32) -> io::Result<bool> {
        Ok(pid == self.0.id())
    }
}

#[cfg(not(windows))]
impl Drop for Process {
    fn drop(&mut self) {
        #[cfg(target_os = "linux")]
        if matches!(self.0.try_wait(), Ok(None)) {
            // The process group was created at spawn and covers future workers.
            unsafe { libc::kill(-(self.0.id() as libc::pid_t), libc::SIGKILL) };
        }
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
