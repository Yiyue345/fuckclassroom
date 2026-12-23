use crate::sidecar::{run_bootstrap_command, SidecarConfig};
use serde::{Deserialize, Serialize};
use std::{
    env,
    ffi::OsString,
    fs, io,
    path::{Component, Path, PathBuf},
};
use tauri::{AppHandle, Manager};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BootstrapPhase {
    CheckingRuntime,
    ProvisioningEnv,
    StartingSidecar,
    Ready,
    Failed,
}

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BootstrapStatus {
    pub phase: BootstrapPhase,
    pub progress: u8,
    pub message: String,
    pub detail: Option<String>,
    pub runtime_mode: String,
    pub app_root: String,
    pub logs_dir: String,
    pub data_dir: String,
    pub python_executable: Option<String>,
    pub uv_path: Option<String>,
    pub sidecar: Option<SidecarConfig>,
    pub error: Option<String>,
}

impl BootstrapStatus {
    pub fn checking() -> Self {
        Self {
            phase: BootstrapPhase::CheckingRuntime,
            progress: 0,
            message: "正在检查运行时…".into(),
            detail: None,
            runtime_mode: if forced_bundle() { "bundled" } else { "dev" }.into(),
            app_root: String::new(),
            logs_dir: String::new(),
            data_dir: String::new(),
            python_executable: None,
            uv_path: None,
            sidecar: None,
            error: None,
        }
    }
}

pub struct ManagedPaths {
    pub app_root: PathBuf,
    pub runtime_python_dir: PathBuf,
    pub core_venv_dir: PathBuf,
    pub plugins_dir: PathBuf,
    pub models_dir: PathBuf,
    pub uv_cache_dir: PathBuf,
    pub logs_dir: PathBuf,
    pub data_dir: PathBuf,
}

impl ManagedPaths {
    fn resolve(
        workspace: &Path,
        bundled_root: Option<PathBuf>,
        app_override: Option<PathBuf>,
        data_override: Option<PathBuf>,
    ) -> Self {
        let bundled = bundled_root.is_some();
        let app_root = app_override
            .or(bundled_root)
            .unwrap_or_else(|| workspace.to_path_buf());
        let data_dir = if bundled {
            app_root.join("data")
        } else {
            data_override.unwrap_or_else(|| app_root.join("data"))
        };
        let state_root = if bundled { &app_root } else { &data_dir };
        Self {
            runtime_python_dir: app_root.join("runtime/python"),
            core_venv_dir: app_root.join("environments/core"),
            plugins_dir: state_root.join("plugins"),
            models_dir: state_root.join("models"),
            uv_cache_dir: state_root.join("cache/uv"),
            logs_dir: state_root.join("logs"),
            data_dir,
            app_root,
        }
    }

    fn ensure(&self, bundled: bool) -> io::Result<()> {
        for dir in [
            &self.app_root,
            &self.data_dir,
            &self.plugins_dir,
            &self.models_dir,
            &self.logs_dir,
            &self.uv_cache_dir,
        ] {
            create_dir(dir)?;
        }
        if bundled {
            create_dir(&self.runtime_python_dir)?;
            create_dir(&self.core_venv_dir)?;
        }
        Ok(())
    }

    pub fn openable(&self, kind: &str) -> Option<&Path> {
        match kind {
            "data" => Some(&self.data_dir),
            "logs" => Some(&self.logs_dir),
            "plugins" => Some(&self.plugins_dir),
            "models" => Some(&self.models_dir),
            _ => None,
        }
    }
}

pub struct LaunchSpec {
    pub runtime_mode: &'static str,
    pub paths: ManagedPaths,
    pub python_executable: PathBuf,
    pub uv_path: Option<PathBuf>,
    pub cwd: PathBuf,
    pub env_vars: Vec<(&'static str, String)>,
    pub module: String,
}

pub struct RuntimePlan {
    workspace: PathBuf,
    manifest_path: Option<PathBuf>,
    pub runtime_mode: &'static str,
    pub paths: ManagedPaths,
}

#[derive(Deserialize)]
struct RuntimeManifest {
    stamp: String,
    python_relpath: Option<PathBuf>,
    uv_relpath: Option<PathBuf>,
    wheelhouse_relpath: Option<PathBuf>,
    requirements_relpath: Option<PathBuf>,
    app_wheel: Option<String>,
    app_wheel_glob: Option<String>,
}

#[derive(Deserialize, Serialize)]
struct RuntimeStamp {
    stamp: String,
}

impl RuntimePlan {
    pub fn resolve(app: &AppHandle) -> io::Result<Self> {
        let workspace = Path::new(env!("CARGO_MANIFEST_DIR"))
            .ancestors()
            .nth(3)
            .ok_or_else(|| io::Error::other("Invalid workspace path"))?
            .to_path_buf();
        let manifest_path = find_manifest(app);
        let bundled = manifest_path.is_some() || forced_bundle();
        let app_override = env_path("FC_APP_ROOT")
            .map(std::path::absolute)
            .transpose()?;
        let bundled_root = if bundled {
            Some(match app_override.as_ref() {
                Some(path) => path.clone(),
                None => bundled_app_root(app)?,
            })
        } else {
            None
        };

        let data_override = env_path("FC_DATA_DIR").map(|path| workspace.join(path));
        Ok(Self {
            paths: ManagedPaths::resolve(&workspace, bundled_root, app_override, data_override),
            runtime_mode: if bundled { "bundled" } else { "dev" },
            manifest_path,
            workspace,
        })
    }

    pub fn prepare(
        self,
        mut progress: impl FnMut(u8, &str) -> io::Result<()>,
        running: impl Fn() -> bool,
    ) -> io::Result<LaunchSpec> {
        let bundled = self.runtime_mode == "bundled";
        self.paths.ensure(bundled)?;
        let (python_executable, uv_path, cwd) = if bundled {
            let manifest = self.manifest_path.as_deref().ok_or_else(|| {
                io::Error::new(io::ErrorKind::NotFound, "Bundled runtime manifest.json was not found")
            })?;
            let (python, uv) = provision(manifest, &self.paths, &mut progress, &running)?;
            let runtime = manifest.parent().ok_or_else(|| io::Error::other("Invalid runtime path"))?;
            if runtime.join("official/pending.txt").is_file() {
                progress(80, "正在离线安装所选插件及依赖…")?;
                let args = [
                    "-I".into(), "-m".into(), "fuckclassroom.bundled_plugins".into(),
                    runtime.as_os_str().into(), self.paths.app_root.as_os_str().into(),
                ];
                run_bootstrap_command(&python, &args, &self.paths.app_root, &[("PYTHONUTF8", "1")], &running)?;
            }
            (python, Some(uv), self.paths.app_root.clone())
        } else {
            let python = env_path("FC_PYTHON_EXE")
                .map(|path| resolve_executable(path, &self.workspace))
                .unwrap_or_else(|| {
                    let venv = self.workspace.join(".venv").join(venv_python_relpath());
                    if venv.is_file() { venv } else { PathBuf::from(python_name()) }
                });
            let uv_name = if cfg!(windows) { "uv.exe" } else { "uv" };
            let uv = env_path("FC_UV_BIN")
                .map(|path| resolve_executable(path, &self.workspace))
                .or_else(|| {
                    env::var_os("PATH").and_then(|path| {
                        env::split_paths(&path)
                            .filter_map(|dir| std::path::absolute(dir.join(uv_name)).ok())
                            .find(|file| file.is_file())
                    })
                });
            (python, uv, self.workspace)
        };

        let mut env_vars: Vec<_> = [
            ("FC_DATA_DIR", &self.paths.data_dir),
            ("FC_PLUGINS_DIR", &self.paths.plugins_dir),
            ("FC_MODELS_DIR", &self.paths.models_dir),
            ("FC_LOGS_DIR", &self.paths.logs_dir),
            ("FC_UV_CACHE_DIR", &self.paths.uv_cache_dir),
        ]
        .into_iter()
        .map(|(key, path)| (key, path.to_string_lossy().into_owned()))
        .collect();
        env_vars.extend([
            ("FC_UV_BIN", uv_path.as_ref().map_or_else(String::new, |path| path.to_string_lossy().into_owned())),
            ("FC_INSTALLER_MODE", if uv_path.is_some() { "uv" } else { "pip" }.into()),
            ("PYTHONUTF8", "1".into()),
            // Override inherited values even when the parent shell is a development shell.
            ("FC_DEV_MODE", if cfg!(debug_assertions) && !bundled { "1" } else { "0" }.into()),
        ]);

        Ok(LaunchSpec {
            runtime_mode: self.runtime_mode,
            paths: self.paths,
            python_executable,
            uv_path,
            cwd,
            env_vars,
            module: env::var("FC_SIDECAR_MODULE")
                .ok()
                .filter(|module| !module.is_empty())
                .unwrap_or_else(|| "fuckclassroom.desktop_runtime".into()),
        })
    }
}

fn env_path(key: &str) -> Option<PathBuf> {
    env::var_os(key).filter(|value| !value.is_empty()).map(PathBuf::from)
}

fn forced_bundle() -> bool {
    env::var("FC_RUNTIME_MODE").as_deref() == Ok("bundled")
}

fn bundled_app_root(app: &AppHandle) -> io::Result<PathBuf> {
    #[cfg(windows)]
    if let Some(local) = env_path("LOCALAPPDATA") {
        return Ok(local.join("FuckClassroom"));
    }
    app.path().app_local_data_dir().map_err(io::Error::other)
}

fn find_manifest(app: &AppHandle) -> Option<PathBuf> {
    let exe_dir = env::current_exe().ok().and_then(|exe| exe.parent().map(Path::to_path_buf));
    [app.path().resource_dir().ok(), exe_dir.clone()]
        .into_iter()
        .flatten()
        .flat_map(|dir| {
            [
                dir.join("resources/runtime/manifest.json"),
                dir.join("runtime/manifest.json"),
            ]
        })
        .chain(exe_dir.into_iter().map(|dir| dir.join("manifest.json")))
        .find(|path| path.is_file())
}

fn python_name() -> &'static str {
    if cfg!(windows) { "python.exe" } else { "python" }
}

fn venv_python_relpath() -> &'static str {
    if cfg!(windows) { "Scripts/python.exe" } else { "bin/python" }
}

fn resolve_executable(path: PathBuf, workspace: &Path) -> PathBuf {
    if path.is_relative() && path.components().count() > 1 {
        workspace.join(path)
    } else {
        path
    }
}

fn create_dir(dir: &Path) -> io::Result<()> {
    fs::create_dir_all(dir)
        .map_err(|error| io::Error::new(error.kind(), format!("{}: {error}", dir.display())))
}

fn resource_path(root: &Path, relative: Option<PathBuf>, default: &str) -> io::Result<PathBuf> {
    let relative = relative.unwrap_or_else(|| PathBuf::from(default));
    if relative.as_os_str().is_empty()
        || !relative.components().all(|part| matches!(part, Component::Normal(_)))
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("Invalid bundled runtime path: {}", relative.display()),
        ));
    }
    Ok(root.join(relative))
}

fn stamp_matches(path: &Path, expected: &str) -> bool {
    fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<RuntimeStamp>(&bytes).ok())
        .is_some_and(|stamp| stamp.stamp == expected)
}

fn write_stamp(path: &Path, stamp: String) -> io::Result<()> {
    let parent = path.parent().ok_or_else(|| io::Error::other("Invalid stamp path"))?;
    let mut file = tempfile::NamedTempFile::new_in(parent)?;
    serde_json::to_writer(file.as_file_mut(), &RuntimeStamp { stamp })?;
    file.as_file().sync_all()?;
    file.persist(path).map_err(|error| error.error)?;
    Ok(())
}

fn app_wheel(wheelhouse: &Path, filename: Option<String>, pattern: Option<String>) -> io::Result<Option<PathBuf>> {
    if let Some(filename) = filename {
        if !filename.ends_with(".whl")
            || filename.contains(['/', '\\'])
            || Path::new(&filename).file_name().and_then(|name| name.to_str()) != Some(filename.as_str())
        {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "Invalid app_wheel filename"));
        }
        return Ok(Some(wheelhouse.join(filename)));
    }
    let Some(pattern) = pattern else { return Ok(None) };
    let pattern = glob::Pattern::new(&pattern).map_err(io::Error::other)?;
    let mut matched = None;
    for entry in fs::read_dir(wheelhouse)? {
        let entry = entry?;
        if entry.file_type()?.is_file()
            && entry.file_name().to_str().is_some_and(|name| name.ends_with(".whl") && pattern.matches(name))
        {
            if matched.replace(entry.path()).is_some() {
                return Err(io::Error::other("app_wheel_glob matched multiple wheels"));
            }
        }
    }
    matched.map(Some).ok_or_else(|| io::Error::other("app_wheel_glob matched no wheels"))
}

fn require_resource(path: &Path, exists: impl FnOnce(&Path) -> bool) -> io::Result<()> {
    if exists(path) {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!("Bundled runtime resource is missing: {}", path.display()),
        ))
    }
}

fn provision(
    manifest_path: &Path,
    paths: &ManagedPaths,
    progress: &mut impl FnMut(u8, &str) -> io::Result<()>,
    running: &impl Fn() -> bool,
) -> io::Result<(PathBuf, PathBuf)> {
    let manifest: RuntimeManifest = serde_json::from_slice(&fs::read(manifest_path)?)?;
    let root = manifest_path.parent().ok_or_else(|| io::Error::other("Invalid manifest path"))?;
    let uv = resource_path(root, manifest.uv_relpath, if cfg!(windows) { "uv/uv.exe" } else { "uv/uv" })?;
    require_resource(&uv, Path::is_file)?;
    let venv_python = paths.core_venv_dir.join(venv_python_relpath());
    let stamp = paths.core_venv_dir.join(".fc-runtime-stamp.json");
    if venv_python.is_file() && stamp_matches(&stamp, &manifest.stamp) {
        return Ok((venv_python, uv));
    }

    let python = resource_path(root, manifest.python_relpath, if cfg!(windows) { "python/python.exe" } else { "python/bin/python3" })?;
    let wheelhouse = resource_path(root, manifest.wheelhouse_relpath, "wheelhouse")?;
    let requirements = resource_path(root, manifest.requirements_relpath, "requirements-core.txt")?;
    require_resource(&python, Path::is_file)?;
    require_resource(&requirements, Path::is_file)?;
    require_resource(&wheelhouse, Path::is_dir)?;
    let wheel = app_wheel(&wheelhouse, manifest.app_wheel, manifest.app_wheel_glob)?;
    if let Some(wheel) = wheel.as_deref() {
        require_resource(wheel, Path::is_file)?;
    }
    let cache = paths.uv_cache_dir.to_string_lossy();
    let run = |label: &str, args: &[OsString]| {
        run_bootstrap_command(&uv, args, &paths.app_root, &[("UV_CACHE_DIR", &cache), ("UV_OFFLINE", "true")], running)
            .map_err(|error| io::Error::new(error.kind(), format!("{label}: {error}")))
    };

    progress(35, "正在创建托管 Python 核心环境…")?;
    // A failed reinstall must never leave a previous success marker behind.
    match fs::remove_file(&stamp) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    run("uv venv", &[
        "venv".into(), "--python".into(), python.into_os_string(),
        "--clear".into(), paths.core_venv_dir.as_os_str().into(),
    ])?;

    progress(65, "正在离线安装核心运行时依赖…")?;
    let install = vec![
        "pip".into(), "install".into(), "--python".into(), venv_python.as_os_str().into(),
        "--no-index".into(), "--find-links".into(), wheelhouse.into_os_string(),
        "--cache-dir".into(), paths.uv_cache_dir.as_os_str().into(),
    ];
    let mut requirements_install = install.clone();
    requirements_install.extend([OsString::from("-r"), requirements.into_os_string()]);
    run("uv pip install (requirements)", &requirements_install)?;
    if let Some(wheel) = wheel {
        let mut wheel_install = install;
        wheel_install.extend([OsString::from("--no-deps"), wheel.into_os_string()]);
        run("uv pip install (app wheel)", &wheel_install)?;
    }
    if !venv_python.is_file() {
        return Err(io::Error::other("Provisioning did not create the core Python executable"));
    }
    if !running() {
        return Err(io::Error::new(io::ErrorKind::Interrupted, "Bootstrap stopped"));
    }
    write_stamp(&stamp, manifest.stamp)?;
    Ok((venv_python, uv))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn managed_root_override_and_dev_data_layout() {
        let workspace = Path::new("workspace");
        let paths = ManagedPaths::resolve(
            workspace,
            Some("installed".into()),
            Some("override".into()),
            Some("dev-data".into()),
        );
        assert_eq!(paths.app_root, Path::new("override"));
        assert_eq!(paths.data_dir, paths.app_root.join("data"));
        assert_eq!(paths.plugins_dir, paths.app_root.join("plugins"));
        assert_eq!(paths.core_venv_dir, paths.app_root.join("environments/core"));

        let paths = ManagedPaths::resolve(workspace, None, None, None);
        assert_eq!(paths.data_dir, workspace.join("data"));
        assert_eq!(paths.uv_cache_dir, workspace.join("data/cache/uv"));

        let paths = ManagedPaths::resolve(workspace, None, Some("override".into()), Some("dev-data".into()));
        assert_eq!(paths.app_root, Path::new("override"));
        assert_eq!(paths.logs_dir, Path::new("dev-data").join("logs"));
        assert!(paths.openable("../data").is_none());
    }

    #[test]
    fn source_launch_sets_an_explicit_dev_mode() {
        let dir = tempfile::tempdir().unwrap();
        let plan = RuntimePlan {
            paths: ManagedPaths::resolve(dir.path(), None, None, None),
            runtime_mode: "dev",
            manifest_path: None,
            workspace: dir.path().to_owned(),
        };
        let spec = plan.prepare(|_, _| Ok(()), || true).unwrap();
        let expected = if cfg!(debug_assertions) { "1" } else { "0" };
        assert!(spec.env_vars.contains(&("FC_DEV_MODE", expected.into())));
    }

    #[test]
    fn stamp_requires_a_valid_exact_match_and_can_be_replaced() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join(".fc-runtime-stamp.json");
        assert!(!stamp_matches(&path, "one"));
        fs::write(&path, "{invalid").unwrap();
        assert!(!stamp_matches(&path, "one"));
        write_stamp(&path, "one".into()).unwrap();
        assert!(stamp_matches(&path, "one"));
        assert!(!stamp_matches(&path, "two"));
        write_stamp(&path, "two".into()).unwrap();
        assert!(stamp_matches(&path, "two"));
    }
}
