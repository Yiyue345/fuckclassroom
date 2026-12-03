use crate::{plugin_views::with_plugin_views, sidecar::SidecarManager};
use base64::{engine::general_purpose::STANDARD, Engine};
use minisign_verify::PublicKey;
use serde::{Deserialize, Serialize};
use std::{
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter, Manager, Url};
use tauri_plugin_updater::{Config, Update, UpdaterExt};
use time::format_description::well_known::Rfc3339;

const STATUS_EVENT: &str = "fc://updater-status";
const PROGRESS_INTERVAL: Duration = Duration::from_millis(150);
const ACTIVE_TASKS: &str = "当前有后台任务正在运行，请等待完成或确认强制安装更新";
const TASK_STATUS_UNKNOWN: &str = "无法确认后台任务状态，请稍后重试或确认强制安装更新";

pub(crate) struct UpdaterSettings {
    endpoints: Vec<Url>,
    pubkey: String,
}

impl UpdaterSettings {
    pub(crate) fn from_app(app: &AppHandle) -> Option<Self> {
        let config = app.config().plugins.0.get("updater")?;
        let config = serde_json::from_value(config.clone()).ok()?;
        Self::resolve(
            config,
            std::env::var("FC_UPDATER_ENDPOINT").ok(),
            std::env::var("FC_UPDATER_PUBKEY").ok(),
        )
    }

    fn resolve(config: Config, endpoint: Option<String>, pubkey: Option<String>) -> Option<Self> {
        let (endpoints, pubkey) = match (endpoint, pubkey) {
            (Some(endpoint), Some(pubkey)) => (vec![Url::parse(endpoint.trim()).ok()?], pubkey),
            (None, None) => (config.endpoints, config.pubkey),
            _ => return None,
        };
        let pubkey = pubkey.trim();
        let decoded = STANDARD.decode(pubkey).ok()?;
        PublicKey::decode(std::str::from_utf8(&decoded).ok()?).ok()?;
        if endpoints.is_empty()
            || endpoints.iter().any(|url| {
                url.scheme() != "https"
                    || !url.has_host()
                    || !url.username().is_empty()
                    || url.password().is_some()
                    || url.fragment().is_some()
            })
        {
            return None;
        }
        Some(Self {
            endpoints,
            pubkey: pubkey.into(),
        })
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Idle,
    Checking,
    Available,
    UpToDate,
    Downloading,
    Downloaded,
    Installing,
    Unconfigured,
    Error,
}

impl Phase {
    fn as_str(self) -> &'static str {
        match self {
            Self::Idle => "idle",
            Self::Checking => "checking",
            Self::Available => "available",
            Self::UpToDate => "up_to_date",
            Self::Downloading => "downloading",
            Self::Downloaded => "downloaded",
            Self::Installing => "installing",
            Self::Unconfigured => "unconfigured",
            Self::Error => "error",
        }
    }
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct UpdaterStatus {
    state: String,
    configured: bool,
    current_version: String,
    available_version: Option<String>,
    notes: Option<String>,
    pub_date: Option<String>,
    downloaded_bytes: u64,
    total_bytes: Option<u64>,
    ready_to_install: bool,
    error: Option<String>,
}

struct Release {
    version: String,
    notes: Option<String>,
    pub_date: Option<String>,
}

struct UpdaterManager<U> {
    phase: Phase,
    status: UpdaterStatus,
    update: Option<U>,
    bytes: Option<Arc<Vec<u8>>>,
    host_stopped: bool,
}

impl<U: Clone> UpdaterManager<U> {
    fn new(current_version: String, configured: bool) -> Self {
        let phase = if configured {
            Phase::Idle
        } else {
            Phase::Unconfigured
        };
        Self {
            phase,
            status: UpdaterStatus {
                state: phase.as_str().into(),
                configured,
                current_version,
                available_version: None,
                notes: None,
                pub_date: None,
                downloaded_bytes: 0,
                total_bytes: None,
                ready_to_install: false,
                error: None,
            },
            update: None,
            bytes: None,
            host_stopped: false,
        }
    }

    fn set_phase(&mut self, phase: Phase) {
        self.phase = phase;
        self.status.state = phase.as_str().into();
        // A failed install keeps the verified package available for a retry.
        self.status.ready_to_install = phase != Phase::Installing && self.bytes.is_some();
        self.status.error = None;
    }

    fn begin_check(&mut self) -> Result<bool, String> {
        match self.phase {
            Phase::Checking | Phase::Downloading | Phase::Installing => {
                return Err("更新操作正在进行，请稍后重试".into());
            }
            Phase::Unconfigured | Phase::Downloaded => return Ok(false),
            _ if self.bytes.is_some() => return Ok(false),
            _ => {}
        }
        self.update = None;
        self.status.available_version = None;
        self.status.notes = None;
        self.status.pub_date = None;
        self.status.downloaded_bytes = 0;
        self.status.total_bytes = None;
        self.set_phase(Phase::Checking);
        Ok(true)
    }

    fn finish_check(&mut self, update: Option<(U, Release)>) {
        if let Some((update, release)) = update {
            self.update = Some(update);
            self.status.available_version = Some(release.version);
            self.status.notes = release.notes;
            self.status.pub_date = release.pub_date;
            self.set_phase(Phase::Available);
        } else {
            self.set_phase(Phase::UpToDate);
        }
    }

    fn begin_download(&mut self) -> Result<U, String> {
        if matches!(self.phase, Phase::Available | Phase::Error) && self.bytes.is_none() {
            if let Some(update) = self.update.clone() {
                self.status.downloaded_bytes = 0;
                self.status.total_bytes = None;
                self.set_phase(Phase::Downloading);
                return Ok(update);
            }
        }
        Err("当前状态无法下载更新，请先检查更新".into())
    }

    fn progress(&mut self, chunk_bytes: u64, total: Option<u64>) {
        self.status.downloaded_bytes = self.status.downloaded_bytes.saturating_add(chunk_bytes);
        self.status.total_bytes = total;
    }

    fn finish_download(&mut self, bytes: Vec<u8>) {
        self.status.downloaded_bytes = bytes.len() as u64;
        self.bytes = Some(Arc::new(bytes));
        self.set_phase(Phase::Downloaded);
    }

    fn install_guard(&self, has_running_tasks: Option<bool>, force: bool) -> Result<(), String> {
        if !self.status.ready_to_install {
            return Err("请先下载并验证更新".into());
        }
        if has_running_tasks == Some(true) && !force {
            return Err(ACTIVE_TASKS.into());
        }
        Ok(())
    }

    fn begin_install(&mut self) -> Result<(U, Arc<Vec<u8>>), String> {
        self.install_guard(None, false)?;
        let update = self.update.clone().ok_or("请先检查更新")?;
        let bytes = self.bytes.clone().ok_or("请先下载并验证更新")?;
        self.set_phase(Phase::Installing);
        Ok((update, bytes))
    }

    fn fail(&mut self, error: String) {
        self.set_phase(Phase::Error);
        self.status.error = Some(error);
    }
}

pub(crate) struct UpdaterState {
    settings: Option<UpdaterSettings>,
    inner: Mutex<UpdaterManager<Update>>,
}

impl UpdaterState {
    pub(crate) fn new(current_version: String, settings: Option<UpdaterSettings>) -> Self {
        Self {
            inner: Mutex::new(UpdaterManager::new(current_version, settings.is_some())),
            settings,
        }
    }

    fn lock(&self) -> Result<std::sync::MutexGuard<'_, UpdaterManager<Update>>, String> {
        self.inner.lock().map_err(|_| "无法读取更新状态".into())
    }

    pub(crate) fn snapshot(&self) -> Result<UpdaterStatus, String> {
        Ok(self.lock()?.status.clone())
    }

    pub(crate) async fn check(&self, app: &AppHandle) -> Result<UpdaterStatus, String> {
        let Some(settings) = &self.settings else {
            return self.snapshot();
        };
        {
            let mut manager = self.lock()?;
            if !manager.begin_check()? {
                return Ok(manager.status.clone());
            }
            emit_status(app, &manager.status);
        }

        let result = async {
            app.updater_builder()
                .endpoints(settings.endpoints.clone())?
                .pubkey(&settings.pubkey)
                .version_comparator(|current, release| release.version > current)
                .configure_client(|client| client.https_only(true))
                // The host is stopped explicitly and stays visible if Windows fails to launch
                // the installer. On success the installer takes care of restarting the app.
                .on_before_exit(|| {})
                .build()?
                .check()
                .await
        }
        .await;
        let mut manager = self.lock()?;
        match result {
            Ok(update) => manager.finish_check(update.map(|update| {
                let release = Release {
                    version: update.version.clone(),
                    notes: update.body.clone(),
                    pub_date: update.date.and_then(|date| date.format(&Rfc3339).ok()),
                };
                (update, release)
            })),
            Err(error) => manager.fail(format!("检查更新失败：{error}")),
        }
        Ok(emit_status(app, &manager.status))
    }

    pub(crate) async fn download(&self, app: &AppHandle) -> Result<UpdaterStatus, String> {
        if self.settings.is_none() {
            return self.snapshot();
        }
        let update = {
            let mut manager = self.lock()?;
            let update = manager.begin_download()?;
            emit_status(app, &manager.status);
            update
        };
        let mut last_emit = None::<Instant>;
        let result = update
            .download(
                |chunk_size, total| {
                    if let Ok(mut manager) = self.lock() {
                        manager.progress(chunk_size as u64, total);
                        let now = Instant::now();
                        if last_emit
                            .is_none_or(|last| now.duration_since(last) >= PROGRESS_INTERVAL)
                        {
                            emit_status(app, &manager.status);
                            last_emit = Some(now);
                        }
                    }
                },
                || {},
            )
            .await;
        let mut manager = self.lock()?;
        match result {
            Ok(bytes) => manager.finish_download(bytes),
            Err(error) => manager.fail(format!("下载或验证更新失败：{error}")),
        }
        Ok(emit_status(app, &manager.status))
    }

    pub(crate) async fn install(
        &self,
        app: &AppHandle,
        has_running_tasks: Option<bool>,
        force: Option<bool>,
    ) -> Result<UpdaterStatus, String> {
        if self.settings.is_none() {
            return self.snapshot();
        }
        let force = force == Some(true);
        let host_stopped = {
            let manager = self.lock()?;
            manager.install_guard(has_running_tasks, force)?;
            manager.host_stopped
        };
        let check_tasks = !force && !host_stopped;
        if check_tasks {
            require_idle_sidecar(app).await?;
        }
        let (update, bytes) = {
            let mut manager = self.lock()?;
            let pending = manager.begin_install()?;
            emit_status(app, &manager.status);
            pending
        };
        if let Err(error) =
            with_plugin_views(app.clone(), |app, pool| pool.close_children(app)).await
        {
            let mut manager = self.lock()?;
            manager.fail(format!("关闭插件页面失败：{error}"));
            return Ok(emit_status(app, &manager.status));
        }
        // Closing native views can wait on the UI thread. Check again before shutting the
        // host down so work that started during that wait can finish.
        if check_tasks {
            if let Err(error) = require_idle_sidecar(app).await {
                let mut manager = self.lock()?;
                manager.set_phase(Phase::Downloaded);
                emit_status(app, &manager.status);
                return Err(error);
            }
        }

        let handle = app.clone();
        let result = tauri::async_runtime::spawn_blocking(move || {
            crate::stop_host(&handle);
            update
                .install(bytes.as_slice())
                .map_err(|error| error.to_string())
        })
        .await;
        let (host_stopped, error) = match result {
            Ok(Ok(())) => {
                // On Windows the installer relaunches the app. macOS and Linux
                // return to the host after installation and need an explicit restart.
                app.request_restart();
                return self.snapshot();
            }
            Ok(Err(error)) => (true, error),
            Err(error) => (false, error.to_string()),
        };
        let mut manager = self.lock()?;
        manager.host_stopped |= host_stopped;
        manager.fail(format!(
            "安装更新失败：{error}。可重试安装或重启应用以恢复后台服务。"
        ));
        Ok(emit_status(app, &manager.status))
    }
}

fn emit_status(app: &AppHandle, status: &UpdaterStatus) -> UpdaterStatus {
    // Queue while changing state to preserve the order of notifications. Emitting
    // directly from this worker can wait on the UI thread while it reads the state.
    let handle = app.clone();
    let event = status.clone();
    let _ = app.run_on_main_thread(move || {
        let _ = handle.emit_to("main", STATUS_EVENT, event);
    });
    status.clone()
}

#[derive(Deserialize)]
struct TaskList {
    tasks: Vec<TaskStatus>,
    #[serde(default)]
    background_activities: Vec<TaskStatus>,
}

#[derive(Deserialize)]
struct TaskStatus {
    status: String,
}

impl TaskList {
    fn has_unfinished_tasks(&self) -> bool {
        self.tasks
            .iter()
            .chain(&self.background_activities)
            .any(|task| !matches!(task.status.as_str(), "succeeded" | "failed" | "cancelled"))
    }
}

async fn require_idle_sidecar(app: &AppHandle) -> Result<(), String> {
    let sidecar = app.state::<Arc<SidecarManager>>();
    let unknown = || TASK_STATUS_UNKNOWN.to_string();
    let config = sidecar.config().map_err(|_| unknown())?;
    let tasks = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(3))
        .build()
        .map_err(|_| unknown())?
        .get(format!("{}/api/v1/tasks", config.base_url))
        .bearer_auth(config.session_token)
        .send()
        .await
        .map_err(|_| unknown())?
        .error_for_status()
        .map_err(|_| unknown())?
        .json::<TaskList>()
        .await
        .map_err(|_| unknown())?;
    if sidecar.config().map_err(|_| unknown())?.session_id != config.session_id {
        return Err(unknown());
    }
    if tasks.has_unfinished_tasks() {
        return Err(ACTIVE_TASKS.into());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, to_value};

    fn manager(configured: bool) -> UpdaterManager<()> {
        UpdaterManager::new("0.3.0-alpha.1".into(), configured)
    }

    fn release() -> Release {
        Release {
            version: "0.3.0".into(),
            notes: Some("修复插件缓存".into()),
            pub_date: Some("2026-12-01T00:00:00Z".into()),
        }
    }

    fn available(manager: &mut UpdaterManager<()>) {
        assert!(manager.begin_check().unwrap());
        manager.finish_check(Some(((), release())));
    }

    fn downloaded() -> UpdaterManager<()> {
        let mut manager = manager(true);
        available(&mut manager);
        manager.begin_download().unwrap();
        manager.finish_download(vec![1, 2, 3]);
        manager
    }

    #[test]
    fn no_configuration_stays_unconfigured() {
        let mut manager = manager(false);
        assert!(!manager.begin_check().unwrap());
        assert!(manager.begin_download().is_err());
        assert!(manager.begin_install().is_err());
        assert_eq!(manager.status.state, "unconfigured");
        assert!(!manager.status.configured);
        assert_eq!(to_value(&manager.status).unwrap()["state"], "unconfigured");
    }

    #[test]
    fn configuration_requires_a_valid_tauri_key_and_https_endpoints() {
        // Public test key from tauri-plugin-updater.
        let key = STANDARD.encode(
            "untrusted comment: minisign public key: A49EF4746FA6E6D7\nRWTX5qZvdPSepDGWg2bz8n6ArQnBMwgQK1geVosorcbLzcunD+KJ+cYe",
        );
        assert!(UpdaterSettings::resolve(Config::default(), None, None).is_none());
        assert!(UpdaterSettings::resolve(Config::default(), None, Some(key.clone())).is_none());
        let endpoint = "https://updates.example.org/latest.json";
        let settings =
            UpdaterSettings::resolve(Config::default(), Some(endpoint.into()), Some(key.clone()))
                .unwrap();
        assert_eq!(settings.endpoints[0].as_str(), endpoint);
        assert_eq!(settings.pubkey, key);
        assert!(UpdaterSettings::resolve(
            Config::default(),
            Some(endpoint.into()),
            Some(STANDARD.encode("invalid public key")),
        )
        .is_none());
        assert!(UpdaterSettings::resolve(
            Config::default(),
            Some("http://updates.example.org/latest.json".into()),
            Some(key.clone()),
        )
        .is_none());
        let config = Config {
            endpoints: vec![Url::parse(endpoint).unwrap()],
            pubkey: key,
            ..Config::default()
        };
        assert!(UpdaterSettings::resolve(config, None, None).is_some());
    }

    #[test]
    fn checks_for_updates_and_rejects_overlapping_operations() {
        let mut manager = manager(true);
        assert_eq!(manager.status.state, "idle");
        assert!(manager.status.configured);
        assert!(manager.begin_download().is_err());
        assert!(manager.begin_install().is_err());
        assert!(manager.begin_check().unwrap());
        assert_eq!(manager.status.state, "checking");
        assert!(manager.begin_check().is_err());
        assert!(manager.begin_download().is_err());
        manager.finish_check(None);
        assert_eq!(manager.status.state, "up_to_date");
        assert!(manager.begin_download().is_err());

        available(&mut manager);
        assert_eq!(manager.status.state, "available");
        assert_eq!(manager.status.available_version.as_deref(), Some("0.3.0"));
        assert!(manager.begin_install().is_err());
        manager.begin_download().unwrap();
        assert_eq!(manager.status.state, "downloading");
        assert!(manager.begin_check().is_err());
        assert!(manager.begin_install().is_err());
        assert!(manager.begin_download().is_err());
        manager.finish_download(vec![1, 2, 3]);
        assert_eq!(manager.status.state, "downloaded");
        assert!(manager.status.ready_to_install);
        assert!(!manager.begin_check().unwrap());
        assert!(manager.begin_download().is_err());
    }

    #[test]
    fn active_tasks_keep_the_update_ready_until_explicit_force() {
        let mut manager = downloaded();
        assert_eq!(
            manager.install_guard(Some(true), false).unwrap_err(),
            ACTIVE_TASKS
        );
        assert_eq!(manager.status.state, "downloaded");
        assert!(manager.status.ready_to_install);
        assert!(manager.install_guard(Some(true), true).is_ok());
        assert!(manager.install_guard(Some(false), false).is_ok());
        assert!(manager.install_guard(None, false).is_ok());
        let (_, bytes) = manager.begin_install().unwrap();
        assert_eq!(bytes.as_slice(), [1, 2, 3]);
        assert_eq!(manager.status.state, "installing");
        assert!(!manager.status.ready_to_install);
        assert!(manager.begin_install().is_err());
        assert!(manager.begin_check().is_err());
        assert!(manager.begin_download().is_err());
    }

    #[test]
    fn failures_can_be_retried_and_only_verified_bytes_are_installable() {
        let mut manager = manager(true);
        manager.begin_check().unwrap();
        manager.fail("check failed".into());
        assert_eq!(manager.status.state, "error");
        assert!(manager.begin_download().is_err());
        available(&mut manager);
        assert!(manager.status.error.is_none());
        manager.begin_download().unwrap();
        manager.progress(3, Some(4));
        manager.fail("signature rejected".into());
        assert!(manager.begin_install().is_err());
        manager.begin_download().unwrap();
        assert_eq!(manager.status.downloaded_bytes, 0);
        assert_eq!(manager.status.total_bytes, None);
        manager.finish_download(vec![1, 2, 3]);
        manager.begin_install().unwrap();
        manager.fail("installer failed".into());
        assert_eq!(manager.status.state, "error");
        assert!(manager.status.ready_to_install);
        assert!(!manager.begin_check().unwrap());
        assert_eq!(manager.begin_install().unwrap().1.as_slice(), [1, 2, 3]);
    }

    #[test]
    fn progress_snapshot_uses_camel_case_fields_and_string_states() {
        let mut manager = manager(true);
        available(&mut manager);
        manager.begin_download().unwrap();
        manager.progress(10, None);
        manager.progress(15, Some(100));
        assert_eq!(
            to_value(&manager.status).unwrap(),
            json!({
                "state": "downloading",
                "configured": true,
                "currentVersion": "0.3.0-alpha.1",
                "availableVersion": "0.3.0",
                "notes": "修复插件缓存",
                "pubDate": "2026-12-01T00:00:00Z",
                "downloadedBytes": 25,
                "totalBytes": 100,
                "readyToInstall": false,
                "error": null
            })
        );
        manager.finish_download(vec![0; 100]);
        assert_eq!(manager.status.downloaded_bytes, 100);
        assert_eq!(manager.status.total_bytes, Some(100));
        assert!(manager.status.ready_to_install);
    }

    #[test]
    fn sidecar_only_counts_terminal_tasks_as_finished() {
        let terminal: TaskList = serde_json::from_value(json!({
            "tasks": [{"status": "succeeded"}, {"status": "failed"}, {"status": "cancelled"}]
        }))
        .unwrap();
        assert!(!terminal.has_unfinished_tasks());
        for status in ["running", "queued", "scheduled", "unknown"] {
            let active: TaskList =
                serde_json::from_value(json!({ "tasks": [{ "status": status }] })).unwrap();
            assert!(active.has_unfinished_tasks());
        }
        assert!(serde_json::from_value::<TaskList>(json!({ "tasks": [{}] })).is_err());
    }

    #[test]
    fn running_background_activity_blocks_non_forced_install() {
        let tasks: TaskList = serde_json::from_value(json!({
            "tasks": [],
            "background_activities": [{ "status": "running" }]
        }))
        .unwrap();
        assert!(tasks.has_unfinished_tasks());
        let manager = downloaded();
        assert_eq!(
            manager.install_guard(Some(tasks.has_unfinished_tasks()), false),
            Err(ACTIVE_TASKS.into())
        );
        assert!(manager
            .install_guard(Some(tasks.has_unfinished_tasks()), true)
            .is_ok());
    }
}
