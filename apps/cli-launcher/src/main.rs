use std::env;
use std::ffi::{OsStr, OsString};
use std::fmt::Write as _;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{self, Command, ExitStatus, Stdio};

#[cfg(windows)]
const VENV_PYTHON: &str = "Scripts/python.exe";
#[cfg(not(windows))]
const VENV_PYTHON: &str = "bin/python";

#[cfg(windows)]
const RUNTIME_PYTHON: &str = "runtime/python/python.exe";
#[cfg(not(windows))]
const RUNTIME_PYTHON: &str = "runtime/python/bin/python3";

#[cfg(windows)]
const PATH_PYTHONS: &[&str] = &["python.exe", "python3.exe"];
#[cfg(not(windows))]
const PATH_PYTHONS: &[&str] = &["python3", "python"];

#[cfg(windows)]
const PATH_SEPARATOR: &str = ";";
#[cfg(not(windows))]
const PATH_SEPARATOR: &str = ":";

#[derive(Debug, PartialEq, Eq)]
struct Runtime {
    mode: &'static str,
    python: Option<PathBuf>,
    repo_root: Option<PathBuf>,
    app_root: Option<PathBuf>,
}

#[derive(Default)]
struct SearchPaths<'a> {
    exe_dir: Option<&'a Path>,
    cwd: Option<&'a Path>,
    python_override: Option<PathBuf>,
    app_override: Option<PathBuf>,
    local_app_root: Option<PathBuf>,
    path: Option<OsString>,
}

fn env_path(name: &str) -> Option<PathBuf> {
    env::var_os(name)
        .filter(|value| !value.is_empty())
        .map(PathBuf::from)
}

fn resolve_runtime(
    search: &SearchPaths<'_>,
    is_file: impl Fn(&Path) -> bool,
    is_executable_file: impl Fn(&Path) -> bool,
) -> Runtime {
    let absolute = |path: &Path| match search.cwd {
        Some(cwd) => cwd.join(path),
        None => path.to_path_buf(),
    };
    let source_roots = || {
        search
            .exe_dir
            .into_iter()
            .chain(search.cwd)
            .flat_map(|dir| dir.ancestors().take(6))
            .filter(|dir| is_file(&dir.join("fuckclassroom/__main__.py")))
    };

    if let Some(python) = search
        .python_override
        .as_deref()
        .map(absolute)
        .filter(|p| is_file(p))
    {
        return Runtime {
            mode: "override",
            python: Some(python),
            repo_root: source_roots().next().map(Path::to_path_buf),
            app_root: None,
        };
    }

    let nearby_roots = search
        .exe_dir
        .into_iter()
        .flat_map(|dir| dir.ancestors().take(2));
    let bundled_roots = search
        .app_override
        .as_deref()
        .into_iter()
        .chain(nearby_roots.filter(|_| search.app_override.is_none()))
        .chain(search.local_app_root.as_deref());
    for root in bundled_roots {
        let root = absolute(root);
        let core_python = root.join("environments/core").join(VENV_PYTHON);
        let runtime_python = root.join(RUNTIME_PYTHON);
        if let Some(python) = [core_python, runtime_python]
            .into_iter()
            .find(|p| is_file(p))
        {
            return Runtime {
                mode: "bundled",
                python: Some(python),
                repo_root: None,
                app_root: Some(root),
            };
        }
    }

    let mut repo_root = None;
    for root in source_roots() {
        repo_root.get_or_insert_with(|| root.to_path_buf());
        let python = root.join(".venv").join(VENV_PYTHON);
        if is_file(&python) {
            return Runtime {
                mode: "dev",
                python: Some(python),
                repo_root: Some(root.to_path_buf()),
                app_root: None,
            };
        }
    }

    let python = search.path.as_ref().and_then(|path| {
        PATH_PYTHONS.iter().find_map(|name| {
            env::split_paths(path)
                .map(|dir| absolute(&dir).join(name))
                .find(|candidate| is_executable_file(candidate))
        })
    });
    Runtime {
        mode: "path",
        python,
        repo_root,
        app_root: None,
    }
}

fn is_executable_file(path: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;

        path.metadata()
            .is_ok_and(|metadata| metadata.is_file() && metadata.permissions().mode() & 0o111 != 0)
    }
    #[cfg(not(unix))]
    {
        path.is_file()
    }
}

fn set_default_env(command: &mut Command, name: &str, value: impl AsRef<OsStr>) {
    if env::var_os(name).is_none() {
        command.env(name, value);
    }
}

fn configure_environment(command: &mut Command, runtime: &Runtime) {
    for (name, value) in [
        ("PYTHONDONTWRITEBYTECODE", "1"),
        ("PYTHONUTF8", "1"),
        ("FC_CLI_PROG", "fc"),
    ] {
        set_default_env(command, name, value);
    }
    if let Some(root) = &runtime.repo_root {
        let mut path = root.as_os_str().to_os_string();
        if let Some(existing) = env::var_os("PYTHONPATH").filter(|value| !value.is_empty()) {
            path.push(PATH_SEPARATOR);
            path.push(existing);
        }
        command.env("PYTHONPATH", path);
    }
    if let Some(root) = &runtime.app_root {
        for (name, subdir) in [
            ("FC_DATA_DIR", "data"),
            ("FC_PLUGINS_DIR", "plugins"),
            ("FC_MODELS_DIR", "models"),
            ("FC_LOGS_DIR", "logs"),
            ("FC_UV_CACHE_DIR", "cache/uv"),
        ] {
            set_default_env(command, name, root.join(subdir));
        }
    }
}

fn json_string(value: &str) -> String {
    let mut json = String::from("\"");
    for ch in value.chars() {
        match ch {
            '"' => json.push_str("\\\""),
            '\\' => json.push_str("\\\\"),
            '\u{0}'..='\u{1f}' => write!(json, "\\u{:04x}", ch as u32).unwrap(),
            _ => json.push(ch),
        }
    }
    json.push('"');
    json
}

fn json_path(path: Option<&Path>) -> String {
    path.map_or_else(
        || "null".to_owned(),
        |path| json_string(&path.to_string_lossy()),
    )
}

fn print_info(binary: Option<&Path>, runtime: &Runtime) {
    println!(
        "{{\"ok\":{},\"binary\":{},\"mode\":{},\"python\":{},\"repo_root\":{},\"app_root\":{}}}",
        runtime.python.is_some(),
        json_path(binary),
        json_string(runtime.mode),
        json_path(runtime.python.as_deref()),
        json_path(runtime.repo_root.as_deref()),
        json_path(runtime.app_root.as_deref()),
    );
}

fn launcher_error(args: &[OsString], code: &str, message: &str) -> i32 {
    if args.iter().any(|arg| arg == "--json") {
        println!("{{\"ok\":false,\"command\":\"\",\"error\":{{\"code\":{},\"message\":{}}},\"meta\":{{}}}}",
            json_string(code), json_string(message));
    } else {
        eprintln!("fc: {message}");
    }
    1
}

#[cfg(windows)]
fn keep_waiting_on_interrupt() -> io::Result<()> {
    #[link(name = "kernel32")]
    extern "system" {
        fn SetConsoleCtrlHandler(handler: extern "system" fn(u32) -> i32, add: i32) -> i32;
    }
    extern "system" fn handle_interrupt(event: u32) -> i32 {
        const CTRL_C_EVENT: u32 = 0;
        const CTRL_BREAK_EVENT: u32 = 1;
        i32::from(matches!(event, CTRL_C_EVENT | CTRL_BREAK_EVENT))
    }

    // Register a handler on the parent only. Windows delivers the console event to Python too.
    if unsafe { SetConsoleCtrlHandler(handle_interrupt, 1) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(unix)]
fn keep_waiting_on_interrupt() -> io::Result<()> {
    use std::ffi::{c_int, c_void};

    extern "C" {
        fn signal(number: c_int, handler: extern "C" fn(c_int)) -> *mut c_void;
    }
    extern "C" fn handle_interrupt(_: c_int) {}

    const SIGINT: c_int = 2;
    // An installed handler is reset when the child executes Python; SIG_IGN would be inherited.
    if unsafe { signal(SIGINT, handle_interrupt) } as usize == usize::MAX {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn exit_code(status: ExitStatus) -> i32 {
    #[cfg(windows)]
    if status.code() == Some(0xC000_013A_u32 as i32) {
        return 130;
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::ExitStatusExt;

        if let Some(signal) = status.signal() {
            return 128 + signal;
        }
    }
    status.code().unwrap_or(1)
}

fn run() -> i32 {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let binary = env::current_exe().ok();
    let cwd = env::current_dir().ok();
    let search = SearchPaths {
        exe_dir: binary.as_deref().and_then(Path::parent),
        cwd: cwd.as_deref(),
        python_override: env_path("FC_PYTHON"),
        app_override: env_path("FC_APP_ROOT"),
        local_app_root: if cfg!(windows) {
            env_path("LOCALAPPDATA").map(|path| path.join("FuckClassroom"))
        } else {
            None
        },
        path: env::var_os("PATH"),
    };
    let runtime = resolve_runtime(&search, Path::is_file, is_executable_file);
    if args.first().is_some_and(|arg| arg == "--launcher-info") {
        print_info(binary.as_deref(), &runtime);
        return 0;
    }

    let Some(python) = &runtime.python else {
        return launcher_error(&args, "python_not_found",
            "找不到 Python。请设置 FC_PYTHON 或将 Python 加入 PATH。 Python not found. Set FC_PYTHON or add Python to PATH.");
    };
    let mut command = Command::new(python);
    command
        .args(["-B", "-m", "fuckclassroom"])
        .args(&args)
        .stdin(Stdio::inherit())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit());
    configure_environment(&mut command, &runtime);
    if let Err(error) = keep_waiting_on_interrupt() {
        return launcher_error(
            &args,
            "interrupt_handler_failed",
            &format!("无法设置 Ctrl+C 处理程序。 Could not register the Ctrl+C handler: {error}"),
        );
    }
    match command.spawn() {
        Ok(mut child) => match child.wait() {
            Ok(status) => exit_code(status),
            Err(error) => launcher_error(
                &args,
                "python_wait_failed",
                &format!("无法等待 Python 退出。 Could not wait for Python: {error}"),
            ),
        },
        Err(error) => launcher_error(
            &args,
            "python_spawn_failed",
            &format!(
                "无法启动 Python。 Could not start Python ({}): {error}",
                python.display()
            ),
        ),
    }
}

fn main() {
    process::exit(run());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn resolve(search: &SearchPaths<'_>, files: &[PathBuf]) -> Runtime {
        let exists = |path: &Path| files.iter().any(|file| file == path);
        resolve_runtime(search, exists, exists)
    }

    #[test]
    fn existing_python_override_wins_and_keeps_source_imports() {
        let repo = Path::new("repo");
        let exe_dir = repo.join("target/release");
        let python = repo.join("alternate-python");
        let search = SearchPaths {
            exe_dir: Some(&exe_dir),
            cwd: Some(repo),
            python_override: Some(PathBuf::from("alternate-python")),
            app_override: Some(PathBuf::from("app")),
            ..SearchPaths::default()
        };
        let runtime = resolve(
            &search,
            &[
                python.clone(),
                repo.join("app").join(RUNTIME_PYTHON),
                repo.join(".venv").join(VENV_PYTHON),
                repo.join("fuckclassroom/__main__.py"),
            ],
        );
        assert_eq!(runtime.mode, "override");
        assert_eq!(runtime.python, Some(python));
        assert_eq!(runtime.repo_root.as_deref(), Some(repo));
    }

    #[test]
    fn bundled_parent_prefers_core_and_falls_back_to_runtime_python() {
        let root = Path::new("app");
        let exe_dir = root.join("bin");
        let core_python = root.join("environments/core").join(VENV_PYTHON);
        let runtime_python = root.join(RUNTIME_PYTHON);
        let search = SearchPaths {
            exe_dir: Some(&exe_dir),
            python_override: Some(PathBuf::from("missing")),
            ..SearchPaths::default()
        };
        let runtime = resolve(&search, &[core_python.clone(), runtime_python.clone()]);
        assert_eq!(runtime.mode, "bundled");
        assert_eq!(runtime.python, Some(core_python));
        assert_eq!(runtime.app_root.as_deref(), Some(root));
        assert_eq!(
            resolve(&search, std::slice::from_ref(&runtime_python)).python,
            Some(runtime_python)
        );
    }

    #[test]
    fn explicit_app_root_precedes_local_installation() {
        let search = SearchPaths {
            app_override: Some(PathBuf::from("explicit")),
            exe_dir: Some(Path::new("nearby")),
            local_app_root: Some(PathBuf::from("local/FuckClassroom")),
            ..SearchPaths::default()
        };
        let explicit = Path::new("explicit").join(RUNTIME_PYTHON);
        let nearby = Path::new("nearby").join(RUNTIME_PYTHON);
        let local = Path::new("local/FuckClassroom").join(RUNTIME_PYTHON);
        assert_eq!(
            resolve(&search, &[explicit.clone(), nearby.clone(), local.clone()]).python,
            Some(explicit)
        );
        assert_eq!(
            resolve(&search, &[nearby, local.clone()]).python,
            Some(local)
        );
    }

    #[test]
    fn searches_executable_ancestors_before_working_directory_ancestors() {
        let exe_dir = Path::new("exe-repo/one/two/three/four/five");
        let cwd = Path::new("cwd-repo/subdir");
        let search = SearchPaths {
            exe_dir: Some(exe_dir),
            cwd: Some(cwd),
            ..SearchPaths::default()
        };
        let exe_python = Path::new("exe-repo/.venv").join(VENV_PYTHON);
        let cwd_python = Path::new("cwd-repo/.venv").join(VENV_PYTHON);
        let cwd_marker = PathBuf::from("cwd-repo/fuckclassroom/__main__.py");
        let runtime = resolve(
            &search,
            &[
                exe_python.clone(),
                PathBuf::from("exe-repo/fuckclassroom/__main__.py"),
                cwd_python.clone(),
                cwd_marker.clone(),
            ],
        );
        assert_eq!(runtime.mode, "dev");
        assert_eq!(runtime.python, Some(exe_python.clone()));
        assert_eq!(runtime.repo_root.as_deref(), Some(Path::new("exe-repo")));
        let runtime = resolve(&search, &[exe_python, cwd_python.clone(), cwd_marker]);
        assert_eq!(runtime.python, Some(cwd_python));
    }

    #[test]
    fn path_fallback_keeps_source_root_without_venv() {
        let dir = Path::new("path with spaces");
        let search = SearchPaths {
            exe_dir: Some(Path::new("repo/output/cli")),
            path: Some(env::join_paths([dir]).unwrap()),
            ..SearchPaths::default()
        };
        let marker = PathBuf::from("repo/fuckclassroom/__main__.py");
        let python = dir.join(PATH_PYTHONS[0]);
        let runtime = resolve(&search, &[marker, python.clone()]);
        assert_eq!(runtime.mode, "path");
        assert_eq!(runtime.repo_root.as_deref(), Some(Path::new("repo")));
        assert_eq!(runtime.python, Some(python.clone()));

        let path_only = resolve(&search, std::slice::from_ref(&python));
        assert_eq!(path_only.repo_root, None);
        assert_eq!(path_only.python, Some(python));
        assert_eq!(resolve(&search, &[]).python, None);
    }

    #[test]
    fn propagates_child_exit_codes_and_maps_interrupt_to_130() {
        #[cfg(unix)]
        use std::os::unix::process::ExitStatusExt;
        #[cfg(windows)]
        use std::os::windows::process::ExitStatusExt;

        #[cfg(unix)]
        let (error, interrupt) = (42 << 8, 2);
        #[cfg(windows)]
        let (error, interrupt) = (42, 0xC000_013A);

        assert_eq!(exit_code(ExitStatus::from_raw(error)), 42);
        assert_eq!(exit_code(ExitStatus::from_raw(interrupt)), 130);
    }

    #[test]
    fn escapes_paths_and_control_characters_for_json() {
        assert_eq!(
            json_string("C:\\中文\\\"fc\"\n"),
            "\"C:\\\\中文\\\\\\\"fc\\\"\\u000a\""
        );
        assert_eq!(json_path(None), "null");
    }
}
