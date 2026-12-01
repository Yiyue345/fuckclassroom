use std::{
    env,
    ffi::{OsStr, OsString},
    fs::{File, OpenOptions},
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
    Foundation::{SetHandleInformation, HANDLE, HANDLE_FLAG_INHERIT, WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::{
        JobObjects::{
            CreateJobObjectW, IsProcessInJob, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Pipes::CreatePipe,
        Threading::{
            CreateProcessW, DeleteProcThreadAttributeList, GetExitCodeProcess, InitializeProcThreadAttributeList,
            OpenProcess, UpdateProcThreadAttribute, WaitForSingleObject, CREATE_NO_WINDOW,
            CREATE_UNICODE_ENVIRONMENT, EXTENDED_STARTUPINFO_PRESENT, LPPROC_THREAD_ATTRIBUTE_LIST,
            PROCESS_INFORMATION, PROCESS_QUERY_LIMITED_INFORMATION, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
            PROC_THREAD_ATTRIBUTE_JOB_LIST, STARTF_USESTDHANDLES,
            STARTUPINFOEXW,
        },
    },
};

pub struct Process {
    // Drop the Job first. The venv redirector and the actual Python server
    // inherit membership, and the job is not inheritable as a handle.
    job: Option<OwnedHandle>,
    process: OwnedHandle,
    stderr: Option<File>,
}

impl Process {
    pub fn spawn(
        executable: &Path,
        args: &[OsString],
        cwd: &Path,
        variables: &[(&str, &str)],
        stderr_log: Option<&Path>,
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

        let attributes = ProcessAttributes::new(2)?;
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
        let null_io = OpenOptions::new().read(true).write(true).open("NUL")?;
        let (stderr, stderr_writer) = match stderr_log {
            Some(path) => (None, OpenOptions::new().create(true).append(true).open(path)?),
            None => {
                let (reader, writer) = stderr_pipe()?;
                (Some(reader), writer)
            }
        };
        let inherited = [null_io.as_raw_handle(), stderr_writer.as_raw_handle()];
        for handle in inherited {
            check(unsafe { SetHandleInformation(handle, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT) })?;
        }
        check(unsafe {
            UpdateProcThreadAttribute(
                attributes.raw(),
                0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST as usize,
                inherited.as_ptr().cast(),
                size_of::<[HANDLE; 2]>(),
                null_mut(),
                null(),
            )
        })?;

        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        startup.StartupInfo.hStdInput = inherited[0];
        startup.StartupInfo.hStdOutput = inherited[0];
        startup.StartupInfo.hStdError = inherited[1];
        startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
        startup.lpAttributeList = attributes.raw();
        let mut info = PROCESS_INFORMATION::default();

        let mut command = command_line(executable, args);
        let application = wide(executable.as_os_str());
        let application = if executable.components().count() == 1 {
            null()
        } else {
            application.as_ptr()
        };
        let cwd = wide(cwd.as_os_str());
        let environment = child_environment(variables);
        check(unsafe {
            CreateProcessW(
                application,
                command.as_mut_ptr(),
                null(),
                null(),
                1,
                CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT,
                environment.as_ptr().cast(),
                cwd.as_ptr(),
                &startup.StartupInfo,
                &mut info,
            )
        })?;
        let process = own_handle(info.hProcess)?;
        drop(own_handle(info.hThread)?);
        Ok(Self { job: Some(job), process, stderr })
    }

    pub fn take_stderr(&mut self) -> Option<File> {
        self.stderr.take()
    }

    pub fn exit_status(&mut self) -> io::Result<Option<(bool, String)>> {
        match unsafe { WaitForSingleObject(self.process.as_raw_handle(), 0) } {
            WAIT_TIMEOUT => Ok(None),
            WAIT_OBJECT_0 => {
                let mut code = 0;
                check(unsafe { GetExitCodeProcess(self.process.as_raw_handle(), &mut code) })?;
                Ok(Some((code == 0, format!("exit code {code}"))))
            }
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
                self.job.as_ref().expect("process job").as_raw_handle(),
                &mut in_job,
            )
        })?;
        Ok(in_job != 0)
    }
}

impl Drop for Process {
    fn drop(&mut self) {
        // Wait briefly for the launcher after closing the job so a restart
        // does not immediately compete with the old process for files.
        drop(self.job.take());
        unsafe { WaitForSingleObject(self.process.as_raw_handle(), 1_000) };
    }
}

struct ProcessAttributes(Vec<usize>);

impl ProcessAttributes {
    fn new(count: u32) -> io::Result<Self> {
        let mut size = 0;
        // The API reports its required, opaque buffer size on the first call.
        unsafe { InitializeProcThreadAttributeList(null_mut(), count, 0, &mut size) };
        if size == 0 {
            return Err(io::Error::last_os_error());
        }
        let mut buffer = vec![0usize; size.div_ceil(size_of::<usize>())];
        check(unsafe {
            InitializeProcThreadAttributeList(buffer.as_mut_ptr().cast(), count, 0, &mut size)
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

fn stderr_pipe() -> io::Result<(File, File)> {
    let (mut read, mut write) = (null_mut(), null_mut());
    check(unsafe { CreatePipe(&mut read, &mut write, null(), 0) })?;
    let read = own_handle(read)?;
    let write = own_handle(write)?;
    Ok((File::from(read), File::from(write)))
}

fn command_line(executable: &Path, args: &[OsString]) -> Vec<u16> {
    let mut line = Vec::new();
    quote_argument(executable.as_os_str(), &mut line);
    for arg in args {
        line.push(b' ' as u16);
        quote_argument(arg, &mut line);
    }
    line.push(0);
    line
}

fn quote_argument(arg: &OsStr, line: &mut Vec<u16>) {
    const SLASH: u16 = b'\\' as u16;
    const QUOTE: u16 = b'"' as u16;
    line.push(QUOTE);
    let mut slashes = 0;
    for unit in arg.encode_wide() {
        if unit == SLASH {
            slashes += 1;
            continue;
        }
        // Double a run of slashes before a quote and escape the quote itself.
        let count = if unit == QUOTE { slashes * 2 + 1 } else { slashes };
        line.extend(std::iter::repeat(SLASH).take(count));
        line.push(unit);
        slashes = 0;
    }
    line.extend(std::iter::repeat(SLASH).take(slashes * 2));
    line.push(QUOTE);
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

#[cfg(test)]
mod tests {
    use super::*;

    fn quoted(arg: &str) -> String {
        let mut units = Vec::new();
        quote_argument(OsStr::new(arg), &mut units);
        String::from_utf16(&units).unwrap()
    }

    #[test]
    fn quotes_empty_whitespace_and_unicode_arguments() {
        assert_eq!(quoted(""), r#""""#);
        assert_eq!(quoted("a b"), r#""a b""#);
        assert_eq!(quoted("目录\t文件"), "\"目录\t文件\"");
    }

    #[test]
    fn escapes_quotes_and_doubles_backslashes_where_required() {
        assert_eq!(quoted(r#"abc"def"#), r#""abc\"def""#);
        assert_eq!(quoted(r#"abc\"def"#), r#""abc\\\"def""#);
        assert_eq!(quoted(r"C:\data with spaces\"), r#""C:\data with spaces\\""#);
        let args = [OsString::from("-m"), OsString::from("module")];
        let line = command_line(Path::new(r"C:\A B\python.exe"), &args);
        assert_eq!(line.last(), Some(&0));
        assert_eq!(
            String::from_utf16(&line[..line.len() - 1]).unwrap(),
            r#""C:\A B\python.exe" "-m" "module""#
        );
    }
}
