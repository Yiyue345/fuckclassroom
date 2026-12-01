#[cfg(windows)]
mod windows {
    use std::{
        env, io,
        mem::size_of,
        os::windows::{
            ffi::OsStrExt,
            io::{AsRawHandle, FromRawHandle, OwnedHandle},
        },
        path::PathBuf,
        ptr::{null, null_mut},
        thread,
        time::{Duration, Instant},
    };
    use windows_sys::Win32::{
        Foundation::{HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT},
        System::{
            JobObjects::{
                CreateJobObjectW, IsProcessInJob, JobObjectBasicProcessIdList,
                JobObjectExtendedLimitInformation, QueryInformationJobObject,
                SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
                JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            },
            Threading::{
                CreateProcessW, DeleteProcThreadAttributeList, InitializeProcThreadAttributeList,
                OpenProcess, UpdateProcThreadAttribute, WaitForSingleObject, CREATE_NO_WINDOW,
                EXTENDED_STARTUPINFO_PRESENT, LPPROC_THREAD_ATTRIBUTE_LIST, PROCESS_INFORMATION,
                PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
                PROC_THREAD_ATTRIBUTE_JOB_LIST, STARTUPINFOEXW,
            },
        },
    };

    #[test]
    fn closing_job_terminates_child_and_grandchild() {
        let job = own_handle(unsafe { CreateJobObjectW(null(), null()) }, "CreateJobObjectW");
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        check("SetInformationJobObject", unsafe {
            SetInformationJobObject(
                job.as_raw_handle(),
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        });

        let (child, child_pid) = spawn_in_job(&job);
        let grandchild = wait_for_grandchild(&job, &child, child_pid);
        let processes = [("cmd.exe", &child), ("ping.exe", &grandchild)];
        for (name, process) in processes {
            let mut in_job = 0;
            check("IsProcessInJob", unsafe {
                IsProcessInJob(process.as_raw_handle(), job.as_raw_handle(), &mut in_job)
            });
            assert_ne!(in_job, 0, "{name} must belong to this job");
            assert_eq!(
                unsafe { WaitForSingleObject(process.as_raw_handle(), 0) },
                WAIT_TIMEOUT,
                "{name} must still be running before job close",
            );
        }

        drop(job);

        let deadline = Instant::now() + Duration::from_secs(3);
        for (name, process) in processes {
            let remaining = deadline.saturating_duration_since(Instant::now());
            let timeout_ms = remaining.as_millis() as u32;
            assert_eq!(
                unsafe { WaitForSingleObject(process.as_raw_handle(), timeout_ms) },
                WAIT_OBJECT_0,
                "{name} must exit within 3 seconds of closing the job",
            );
        }
    }

    fn spawn_in_job(job: &OwnedHandle) -> (OwnedHandle, u32) {
        let jobs = [job.as_raw_handle()];
        let attributes = ProcessAttributes::new();
        check("UpdateProcThreadAttribute", unsafe {
            UpdateProcThreadAttribute(
                attributes.raw(),
                0,
                PROC_THREAD_ATTRIBUTE_JOB_LIST as usize,
                jobs.as_ptr().cast(),
                size_of::<[HANDLE; 1]>(),
                null_mut(),
                null(),
            )
        });

        let cmd = PathBuf::from(env::var_os("SystemRoot").expect("SystemRoot is set"))
            .join("System32/cmd.exe");
        let application: Vec<u16> = cmd.as_os_str().encode_wide().chain([0]).collect();
        // /D disables AutoRun. The only process cmd starts is the system ping.exe.
        let mut command: Vec<u16> =
            r#"cmd.exe /D /S /C ""%SystemRoot%\System32\ping.exe" -n 30 127.0.0.1 >nul""#
                .encode_utf16()
                .chain([0])
                .collect();
        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
        startup.lpAttributeList = attributes.raw();
        let mut info = PROCESS_INFORMATION::default();
        check("CreateProcessW", unsafe {
            CreateProcessW(
                application.as_ptr(),
                command.as_mut_ptr(),
                null(),
                null(),
                0,
                CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT,
                null(),
                null(),
                &startup.StartupInfo,
                &mut info,
            )
        });

        let child = own_handle(info.hProcess, "CreateProcessW process handle");
        drop(own_handle(info.hThread, "CreateProcessW thread handle"));
        (child, info.dwProcessId)
    }

    fn wait_for_grandchild(job: &OwnedHandle, child: &OwnedHandle, child_pid: u32) -> OwnedHandle {
        // JOBOBJECT_BASIC_PROCESS_ID_LIST ends in a variable-length array.
        #[repr(C)]
        #[derive(Default)]
        struct JobProcessIds {
            assigned: u32,
            listed: u32,
            ids: [usize; 2],
        }

        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            assert_eq!(
                unsafe { WaitForSingleObject(child.as_raw_handle(), 0) },
                WAIT_TIMEOUT,
                "cmd.exe exited before spawning ping.exe",
            );
            let mut members = JobProcessIds::default();
            check("QueryInformationJobObject", unsafe {
                QueryInformationJobObject(
                    job.as_raw_handle(),
                    JobObjectBasicProcessIdList,
                    (&mut members as *mut JobProcessIds).cast(),
                    size_of::<JobProcessIds>() as u32,
                    null_mut(),
                )
            });
            if let Some(&pid) = members.ids[..members.listed as usize]
                .iter()
                .find(|&&pid| pid != child_pid as usize)
            {
                return own_handle(
                    unsafe {
                        OpenProcess(
                            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
                            0,
                            pid as u32,
                        )
                    },
                    "OpenProcess for ping.exe",
                );
            }
            assert!(Instant::now() < deadline, "ping.exe did not join the job");
            thread::sleep(Duration::from_millis(20));
        }
    }

    struct ProcessAttributes(Vec<usize>);

    impl ProcessAttributes {
        fn new() -> Self {
            let mut bytes = 0;
            // The sizing call with a null pointer reports the required allocation.
            unsafe { InitializeProcThreadAttributeList(null_mut(), 1, 0, &mut bytes) };
            assert!(bytes > 0, "attribute list sizing: {}", io::Error::last_os_error());
            let mut buffer = vec![0usize; bytes.div_ceil(size_of::<usize>())];
            check("InitializeProcThreadAttributeList", unsafe {
                InitializeProcThreadAttributeList(buffer.as_mut_ptr().cast(), 1, 0, &mut bytes)
            });
            Self(buffer)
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

    fn own_handle(handle: HANDLE, operation: &str) -> OwnedHandle {
        assert!(!handle.is_null(), "{operation}: {}", io::Error::last_os_error());
        unsafe { OwnedHandle::from_raw_handle(handle) }
    }

    fn check(operation: &str, result: i32) {
        assert_ne!(result, 0, "{operation}: {}", io::Error::last_os_error());
    }
}

#[cfg(not(windows))]
#[test]
fn windows_job_cleanup_is_windows_only() {}
