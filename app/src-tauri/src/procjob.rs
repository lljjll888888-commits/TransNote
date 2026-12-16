//! 子进程跟着主程序一起退出（用户 2026-10-14：「每次把软件关掉的时候把 whisper 的进程
//! 自动关掉，不然每次都自己在后台占用 200MB 的内存」）。
//!
//! 为什么以前关不掉（两个坑叠在一起）：
//!   1. 图形界面的退出路径**根本没调** `asr::shutdown_worker()`（只有无界面入口调了）；
//!   2. 就算调了也杀不干净：`venv\Scripts\python.exe` 只是个 5MB 的**启动器**，
//!      真正加载模型的 python 是它再拉起的**孙进程**。`Child::kill()` 只杀直接子进程，
//!      孙进程被孤儿化后照样占着 ~200MB。
//!
//! 做法：启动时创建一个 Windows 作业对象（Job Object），设 `KILL_ON_JOB_CLOSE`，
//! 把本进程放进去 —— 之后拉起的所有子 / 孙进程自动继承这个作业。主程序**无论怎么退**
//! （正常关窗、崩溃、任务管理器结束），系统都会关掉作业句柄并杀掉作业里的全部进程。
//!
//! 例外：替用户打开的外部程序（资源管理器、系统设置）不能跟着关，
//! 它们用 [`spawn_detached`] 以 `CREATE_BREAKAWAY_FROM_JOB` 脱离作业启动。
//!
//! 不引新依赖：只用 kernel32 的四个函数，手写声明（结构体布局按 x64 SDK 头文件）。

use std::sync::atomic::{AtomicBool, Ordering};

static INSTALLED: AtomicBool = AtomicBool::new(false);

/// 作业是否已经装好（装失败时 [`spawn_detached`] 不加脱离标志，按普通方式启动）
pub fn installed() -> bool {
    INSTALLED.load(Ordering::SeqCst)
}

#[cfg(windows)]
#[allow(non_snake_case, non_camel_case_types, clippy::upper_case_acronyms)]
mod win {
    use std::ffi::c_void;

    pub type HANDLE = *mut c_void;

    #[repr(C)]
    #[derive(Default)]
    pub struct IO_COUNTERS {
        pub ReadOperationCount: u64,
        pub WriteOperationCount: u64,
        pub OtherOperationCount: u64,
        pub ReadTransferCount: u64,
        pub WriteTransferCount: u64,
        pub OtherTransferCount: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    pub struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        pub PerProcessUserTimeLimit: i64,
        pub PerJobUserTimeLimit: i64,
        pub LimitFlags: u32,
        pub MinimumWorkingSetSize: usize,
        pub MaximumWorkingSetSize: usize,
        pub ActiveProcessLimit: u32,
        pub Affinity: usize,
        pub PriorityClass: u32,
        pub SchedulingClass: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    pub struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        pub BasicLimitInformation: JOBOBJECT_BASIC_LIMIT_INFORMATION,
        pub IoInfo: IO_COUNTERS,
        pub ProcessMemoryLimit: usize,
        pub JobMemoryLimit: usize,
        pub PeakProcessMemoryUsed: usize,
        pub PeakJobMemoryUsed: usize,
    }

    pub const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: i32 = 9;
    pub const JOB_OBJECT_LIMIT_BREAKAWAY_OK: u32 = 0x0000_0800;
    pub const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;
    pub const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;

    #[link(name = "kernel32")]
    extern "system" {
        pub fn CreateJobObjectW(attrs: *mut c_void, name: *const u16) -> HANDLE;
        pub fn SetInformationJobObject(job: HANDLE, class: i32, info: *mut c_void, len: u32) -> i32;
        pub fn AssignProcessToJobObject(job: HANDLE, process: HANDLE) -> i32;
        pub fn GetCurrentProcess() -> HANDLE;
        pub fn CloseHandle(h: HANDLE) -> i32;
    }
}

/// 启动时调一次。失败只记日志（退回旧行为），绝不影响启动。
pub fn install() {
    #[cfg(windows)]
    unsafe {
        use win::*;
        let job = CreateJobObjectW(std::ptr::null_mut(), std::ptr::null());
        if job.is_null() {
            eprintln!("[procjob] 创建作业对象失败：子进程不会随主程序自动退出");
            return;
        }
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        let ok = SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            &mut info as *mut _ as *mut _,
            std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
        );
        if ok == 0 {
            eprintln!("[procjob] 设置作业参数失败：子进程不会随主程序自动退出");
            CloseHandle(job);
            return;
        }
        if AssignProcessToJobObject(job, GetCurrentProcess()) == 0 {
            eprintln!("[procjob] 把本进程放进作业失败：子进程不会随主程序自动退出");
            CloseHandle(job);
            return;
        }
        // 句柄**故意不关**：它要活到进程结束 —— 进程一退，系统关句柄、杀掉作业里所有进程
        INSTALLED.store(true, Ordering::SeqCst);
        eprintln!("[procjob] 已启用：whisper / 实时字幕等子进程会随主程序一起退出");
    }
}

/// 启动一个**替用户打开**的外部程序（资源管理器、系统设置…）：脱离作业，
/// 这样关掉 TransNote 不会把用户正在看的文件夹窗口一起关掉。
/// 脱离被拒（外层还有不许脱离的作业）就按普通方式再起一次。
pub fn spawn_detached(cmd: &mut std::process::Command) -> std::io::Result<std::process::Child> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        if installed() {
            cmd.creation_flags(win::CREATE_BREAKAWAY_FROM_JOB);
            match cmd.spawn() {
                Ok(c) => return Ok(c),
                Err(e) => {
                    eprintln!("[procjob] 脱离作业启动失败（{e}），按普通方式重试");
                    cmd.creation_flags(0);
                }
            }
        }
    }
    cmd.spawn()
}

#[cfg(all(test, windows))]
mod tests {
    use super::win::*;

    /// 结构体布局必须和 Windows SDK 一致（x64：基本限制 64 字节、扩展限制 144 字节），
    /// 否则 SetInformationJobObject 会因长度不符直接失败。
    #[test]
    fn job_struct_layout_matches_sdk() {
        assert_eq!(std::mem::size_of::<JOBOBJECT_BASIC_LIMIT_INFORMATION>(), 64);
        assert_eq!(std::mem::size_of::<IO_COUNTERS>(), 48);
        assert_eq!(std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>(), 144);
    }
}
