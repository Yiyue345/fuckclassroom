use std::{
    env,
    ffi::{OsStr, OsString},
    io,
    mem::size_of,
    os::windows::{
        ffi::OsStrExt,
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::Path,
    ptr::{null, null_mut},
};
use windows_sys::Win32::{
    Foundation::{HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::{
        JobObjects::{
            CreateJobObjectW, IsProcessInJob, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Threading::{
            CreateProcessW, DeleteProcThreadAttributeList, InitializeProcThreadAttributeList,
            OpenProcess, UpdateProcThreadAttribute, WaitForSingleObject, CREATE_NO_WINDOW,
            CREATE_UNICODE_ENVIRONMENT, EXTENDED_STARTUPINFO_PRESENT, LPPROC_THREAD_ATTRIBUTE_LIST,
            PROCESS_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION, PROC_THREAD_ATTRIBUTE_JOB_LIST,
            STARTUPINFOEXW,
        },
    },
};

pub struct Process {
    // Drop the Job first. The venv redirector and the actual Python server
    // inherit membership, and the job is not inheritable as a handle.
    job: OwnedHandle,
    process: OwnedHandle,
}

impl Process {
    pub fn spawn(
        executable: &Path,
        workspace: &Path,
        handshake: &Path,
        variables: &[(&str, &str)],
    ) -> io::Result<Self> {
        let job = own_handle(unsafe { CreateJobObjectW(null(), null()) })?;
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        check(unsafe {
            SetInformationJobObject(
                job.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        })?;

        let attributes = ProcessAttributes::new()?;
        let jobs = [job.as_raw_handle()];
        // Starting in the job is atomic. Assigning after spawn races against
        // the Windows venv launcher creating a Python child of its own.
        check(unsafe {
            UpdateProcThreadAttribute(
                attributes.raw(),
                0,
                PROC_THREAD_ATTRIBUTE_JOB_LIST as usize,
                jobs.as_ptr().cast(),
                size_of::<[HANDLE; 1]>(),
                null_mut(),
                null(),
            )
        })?;
        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
        startup.lpAttributeList = attributes.raw();
        let mut info = PROCESS_INFORMATION::default();

        // Windows file names cannot contain a quote, and both paths name files
        // (no trailing backslash before the closing quote).
        let mut command = OsString::from("\"");
        command.push(executable);
        command.push("\" -m fuckclassroom.desktop_sidecar --handshake-file \"");
        command.push(handshake);
        command.push("\"");
        let mut command = wide(&command);
        let cwd = wide(workspace.as_os_str());
        let environment = child_environment(variables);
        check(unsafe {
            CreateProcessW(
                null(),
                command.as_mut_ptr(),
                null(),
                null(),
                0,
                CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT,
                environment.as_ptr().cast(),
                cwd.as_ptr(),
                &startup.StartupInfo,
                &mut info,
            )
        })?;
        let process = own_handle(info.hProcess)?;
        drop(own_handle(info.hThread)?);
        Ok(Self { job, process })
    }

    pub fn is_running(&mut self) -> io::Result<bool> {
        match unsafe { WaitForSingleObject(self.process.as_raw_handle(), 0) } {
            WAIT_TIMEOUT => Ok(true),
            WAIT_OBJECT_0 => Ok(false),
            _ => Err(io::Error::last_os_error()),
        }
    }

    pub fn owns_pid(&self, pid: u32) -> io::Result<bool> {
        let process =
            own_handle(unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) })?;
        let mut in_job = 0;
        check(unsafe {
            IsProcessInJob(
                process.as_raw_handle(),
                self.job.as_raw_handle(),
                &mut in_job,
            )
        })?;
        Ok(in_job != 0)
    }
}

struct ProcessAttributes(Vec<usize>);

impl ProcessAttributes {
    fn new() -> io::Result<Self> {
        let mut size = 0;
        // The API reports its required, opaque buffer size on the first call.
        unsafe { InitializeProcThreadAttributeList(null_mut(), 1, 0, &mut size) };
        if size == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut buffer = vec![0usize; size.div_ceil(size_of::<usize>())];
        check(unsafe {
            InitializeProcThreadAttributeList(buffer.as_mut_ptr().cast(), 1, 0, &mut size)
        })?;
        Ok(Self(buffer))
    }

    fn raw(&self) -> LPPROC_THREAD_ATTRIBUTE_LIST {
        self.0.as_ptr().cast_mut().cast()
    }
}

impl Drop for ProcessAttributes {
    fn drop(&mut self) {
        unsafe { DeleteProcThreadAttributeList(self.raw()) };
    }
}

fn check(ok: i32) -> io::Result<()> {
    if ok != 0 {
        Ok(())
    } else {
        Err(io::Error::last_os_error())
    }
}

fn own_handle(handle: HANDLE) -> io::Result<OwnedHandle> {
    if handle.is_null() {
        Err(io::Error::last_os_error())
    } else {
        Ok(unsafe { OwnedHandle::from_raw_handle(handle) })
    }
}

fn wide(text: &OsStr) -> Vec<u16> {
    text.encode_wide().chain([0]).collect()
}

fn child_environment(overrides: &[(&str, &str)]) -> Vec<u16> {
    let mut variables: Vec<_> = env::vars_os()
        .filter(|(name, _)| {
            !overrides
                .iter()
                .any(|(key, _)| name.to_string_lossy().eq_ignore_ascii_case(key))
        })
        .collect();
    variables.extend(
        overrides
            .iter()
            .map(|(key, value)| (OsString::from(key), OsString::from(value))),
    );
    variables.sort_by_cached_key(|(name, _)| name.to_string_lossy().to_uppercase());
    let mut block = Vec::new();
    for (mut name, value) in variables {
        name.push("=");
        name.push(value);
        block.extend(wide(&name));
    }
    block.push(0);
    block
}
