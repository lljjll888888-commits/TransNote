//! 主线程卡顿诊断（默认关闭；设环境变量 `TRANSNOTE_UI_DIAG=1` 才开）。
//!
//! 为什么要它（用户 2026-10-17）：快速滚动"体感没超过 30 帧"、点最大化 / 还原要 1 秒多才有反应；
//! Edge 打开长网页很流畅，只有 TransNote 卡。从程序外面给主窗口发空消息测到：空闲时主线程 0.6ms 就回应，
//! 一滚动 / 一点最大化就反复卡住 100～500ms。WebView2 的网页窗口挂在程序主窗口下面，主线程一卡，
//! 网页收输入、窗口改尺寸都跟着排队。但 80 个后端命令全是异步的，主线程到底在忙什么，从外面看不出来。
//!
//! 开启后写 `<数据目录>/work/logs/uidiag-YYYYMMDD.log`：
//!   1. 每 20ms 给主窗口发一次 WM_NULL，回得慢（≥ 50ms）就记一笔"卡住 N ms"；
//!   2. 卡住期间每 25ms 抓一次主线程调用栈（模块 + 函数名，靠 exe 旁边的 pdb），卡完一起写出来；
//!   3. 用线程级消息钩子统计主线程每秒收到的窗口消息（按 消息 × 窗口类），
//!      同步发来的消息（SendMessage）单条处理超过 30ms 也单独记。
//! 全程不碰界面、不改任何行为；不开环境变量时这个文件里的代码一行都不执行。

#[cfg(all(windows, target_arch = "x86_64"))]
mod imp {
    use std::cell::RefCell;
    use std::collections::HashMap;
    use std::ffi::c_void;
    use std::io::Write;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::mpsc::{channel, Sender};
    use std::sync::{Mutex, OnceLock};
    use std::time::{Duration, Instant};

    // ---------------- Win32（只声明用到的十几个） ----------------
    #[repr(C)]
    #[allow(dead_code)]
    struct Msg {
        hwnd: isize,
        message: u32,
        wparam: usize,
        lparam: isize,
        time: u32,
        pt: [i32; 2],
        private: u32,
    }
    #[repr(C)]
    #[allow(dead_code)]
    struct CwpStruct {
        lparam: isize,
        wparam: usize,
        message: u32,
        hwnd: isize,
    }
    #[repr(C)]
    #[allow(dead_code)]
    struct CwpRetStruct {
        lresult: isize,
        lparam: isize,
        wparam: usize,
        message: u32,
        hwnd: isize,
    }
    /// x64 CONTEXT：1232 字节、16 字节对齐；ContextFlags @0x30，Rsp @0x98，Rip @0xF8
    #[repr(C, align(16))]
    struct Context([u8; 1232]);
    impl Context {
        fn get(&self, off: usize) -> u64 {
            u64::from_le_bytes(self.0[off..off + 8].try_into().unwrap())
        }
        fn set(&mut self, off: usize, v: u64) {
            self.0[off..off + 8].copy_from_slice(&v.to_le_bytes());
        }
    }
    const CTX_RSP: usize = 0x98;
    const CTX_RIP: usize = 0xF8;

    type HookProc = unsafe extern "system" fn(i32, usize, isize) -> isize;
    #[link(name = "user32")]
    extern "system" {
        fn SetWindowsHookExW(id: i32, f: HookProc, hmod: isize, tid: u32) -> isize;
        fn CallNextHookEx(h: isize, code: i32, w: usize, l: isize) -> isize;
        fn GetClassNameW(h: isize, buf: *mut u16, n: i32) -> i32;
        fn GetClipboardFormatNameW(fmt: u32, buf: *mut u16, n: i32) -> i32;
        fn SendMessageTimeoutW(h: isize, msg: u32, w: usize, l: isize, flags: u32, timeout: u32, res: *mut usize) -> isize;
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentThreadId() -> u32;
        fn OpenThread(access: u32, inherit: i32, tid: u32) -> isize;
        fn SuspendThread(h: isize) -> u32;
        fn ResumeThread(h: isize) -> u32;
        fn GetThreadContext(h: isize, ctx: *mut Context) -> i32;
        fn RtlLookupFunctionEntry(pc: u64, base: *mut u64, hist: *mut c_void) -> *mut c_void;
        fn RtlVirtualUnwind(t: u32, base: u64, pc: u64, f: *mut c_void, ctx: *mut Context, hd: *mut *mut c_void, est: *mut u64, nv: *mut c_void) -> *mut c_void;
        fn GetModuleHandleExW(flags: u32, addr: *const u16, out: *mut isize) -> i32;
        fn GetModuleFileNameW(h: isize, buf: *mut u16, n: u32) -> u32;
        fn GetCurrentProcess() -> *mut c_void;
        fn LoadLibraryW(name: *const u16) -> isize;
        fn GetProcAddress(h: isize, name: *const u8) -> *mut c_void;
    }
    const WH_GETMESSAGE: i32 = 3;
    const WH_CALLWNDPROC: i32 = 4;
    const WH_CALLWNDPROCRET: i32 = 12;
    const PM_REMOVE: usize = 1;

    // ---------------- 共享状态 ----------------
    static T0: OnceLock<Instant> = OnceLock::new();
    static LOG: OnceLock<Mutex<Sender<String>>> = OnceLock::new();
    /// 正在等主线程回应的那次 WM_NULL 是什么时候发的（微秒，0 = 没在等）
    static PING_START_US: AtomicU64 = AtomicU64::new(0);
    /// 主线程"刚取出的投递消息" + "正在处理的同步消息栈"（采样时用来归因）
    static CUR: Mutex<(u32, isize, Vec<u32>)> = Mutex::new((0, 0, Vec::new()));
    /// 卡住期间抓到的调用栈（已经翻成文字）
    static SAMPLES: Mutex<Vec<String>> = Mutex::new(Vec::new());
    static HOOKS: OnceLock<[isize; 3]> = OnceLock::new();

    fn now_us() -> u64 {
        T0.get().map(|t| t.elapsed().as_micros() as u64).unwrap_or(0)
    }
    fn log(line: String) {
        if let Some(tx) = LOG.get() {
            if let Ok(tx) = tx.lock() {
                let _ = tx.send(line);
            }
        }
    }

    // ---------------- 消息名 ----------------
    fn wide_to_string(buf: &[u16], n: i32) -> String {
        String::from_utf16_lossy(&buf[..n.max(0) as usize])
    }
    fn msg_name(m: u32) -> String {
        let known = match m {
            0x0000 => "WM_NULL", 0x0005 => "WM_SIZE", 0x0003 => "WM_MOVE", 0x0006 => "WM_ACTIVATE", 0x0007 => "WM_SETFOCUS",
            0x0008 => "WM_KILLFOCUS", 0x000F => "WM_PAINT", 0x0014 => "WM_ERASEBKGND", 0x001C => "WM_ACTIVATEAPP",
            0x0020 => "WM_SETCURSOR", 0x0021 => "WM_MOUSEACTIVATE", 0x0024 => "WM_GETMINMAXINFO", 0x003D => "WM_GETOBJECT",
            0x0046 => "WM_WINDOWPOSCHANGING", 0x0047 => "WM_WINDOWPOSCHANGED", 0x007F => "WM_GETICON", 0x0081 => "WM_NCCREATE",
            0x0083 => "WM_NCCALCSIZE", 0x0084 => "WM_NCHITTEST", 0x0085 => "WM_NCPAINT", 0x0086 => "WM_NCACTIVATE",
            0x00A0 => "WM_NCMOUSEMOVE", 0x00A1 => "WM_NCLBUTTONDOWN", 0x00FF => "WM_INPUT", 0x0100 => "WM_KEYDOWN",
            0x0101 => "WM_KEYUP", 0x0102 => "WM_CHAR", 0x0112 => "WM_SYSCOMMAND", 0x0113 => "WM_TIMER",
            0x0200 => "WM_MOUSEMOVE", 0x0201 => "WM_LBUTTONDOWN", 0x0202 => "WM_LBUTTONUP", 0x020A => "WM_MOUSEWHEEL",
            0x0210 => "WM_PARENTNOTIFY", 0x0214 => "WM_SIZING", 0x0216 => "WM_MOVING", 0x0231 => "WM_ENTERSIZEMOVE",
            0x0232 => "WM_EXITSIZEMOVE", 0x02A3 => "WM_MOUSELEAVE", 0x0281 => "WM_IME_SETCONTEXT", 0x0282 => "WM_IME_NOTIFY",
            0x02E0 => "WM_DPICHANGED", 0x031E => "WM_DWMCOMPOSITIONCHANGED", 0x0318 => "WM_PRINTCLIENT",
            _ => "",
        };
        if !known.is_empty() {
            return known.to_string();
        }
        if (0xC000..=0xFFFF).contains(&m) {
            let mut buf = [0u16; 128];
            let n = unsafe { GetClipboardFormatNameW(m, buf.as_mut_ptr(), 128) };
            if n > 0 {
                return format!("注册消息\"{}\"", wide_to_string(&buf, n));
            }
        }
        if (0x0400..0x8000).contains(&m) {
            return format!("WM_USER+{}", m - 0x400);
        }
        if (0x8000..0xC000).contains(&m) {
            return format!("WM_APP+{}", m - 0x8000);
        }
        format!("0x{m:04X}")
    }

    // ---------------- 钩子（都在主线程上跑） ----------------
    struct HookState {
        classes: HashMap<isize, String>,
        counts: HashMap<(u32, String, bool), u32>,
        sent_stack: Vec<(u32, isize, Instant)>,
        window_start: Instant,
    }
    thread_local! {
        static ST: RefCell<Option<HookState>> = const { RefCell::new(None) };
    }
    fn class_of(st: &mut HookState, h: isize) -> String {
        if let Some(c) = st.classes.get(&h) {
            return c.clone();
        }
        let mut buf = [0u16; 96];
        let n = unsafe { GetClassNameW(h, buf.as_mut_ptr(), 96) };
        let c = if n > 0 { wide_to_string(&buf, n) } else { format!("hwnd{h:x}") };
        if st.classes.len() < 512 {
            st.classes.insert(h, c.clone());
        }
        c
    }
    fn with_state(f: impl FnOnce(&mut HookState)) {
        ST.with(|s| {
            if let Ok(mut s) = s.try_borrow_mut() {
                let st = s.get_or_insert_with(|| HookState {
                    classes: HashMap::new(),
                    counts: HashMap::new(),
                    sent_stack: Vec::new(),
                    window_start: Instant::now(),
                });
                f(st);
            }
        });
    }
    fn count(st: &mut HookState, msg: u32, hwnd: isize, sent: bool) {
        let c = class_of(st, hwnd);
        *st.counts.entry((msg, c, sent)).or_insert(0) += 1;
        if st.window_start.elapsed() >= Duration::from_secs(1) {
            let total: u32 = st.counts.values().sum();
            if total >= 150 {
                let mut v: Vec<_> = st.counts.drain().collect();
                v.sort_by(|a, b| b.1.cmp(&a.1));
                let top: Vec<String> = v
                    .iter()
                    .take(8)
                    .map(|((m, c, s), n)| format!("{}{}@{} ×{}", if *s { "[同步]" } else { "" }, msg_name(*m), c, n))
                    .collect();
                log(format!("[{:>8.3}s] 这一秒主线程收到 {total} 条消息：{}", now_us() as f64 / 1e6, top.join("，")));
            } else {
                st.counts.clear();
            }
            st.window_start = Instant::now();
        }
    }

    unsafe extern "system" fn getmsg_hook(code: i32, w: usize, l: isize) -> isize {
        if code >= 0 && w == PM_REMOVE && l != 0 {
            let m = &*(l as *const Msg);
            let (msg, hwnd) = (m.message, m.hwnd);
            if let Ok(mut c) = CUR.try_lock() {
                c.0 = msg;
                c.1 = hwnd;
            }
            if hwnd != 0 {
                with_state(|st| count(st, msg, hwnd, false));
            }
        }
        CallNextHookEx(0, code, w, l)
    }
    unsafe extern "system" fn callwnd_hook(code: i32, w: usize, l: isize) -> isize {
        if code >= 0 && l != 0 {
            let c = &*(l as *const CwpStruct);
            let (msg, hwnd) = (c.message, c.hwnd);
            if let Ok(mut cur) = CUR.try_lock() {
                if cur.2.len() < 64 {
                    cur.2.push(msg);
                }
            }
            with_state(|st| {
                if st.sent_stack.len() < 256 {
                    st.sent_stack.push((msg, hwnd, Instant::now()));
                }
                count(st, msg, hwnd, true);
            });
        }
        CallNextHookEx(0, code, w, l)
    }
    unsafe extern "system" fn callwndret_hook(code: i32, w: usize, l: isize) -> isize {
        if code >= 0 && l != 0 {
            let c = &*(l as *const CwpRetStruct);
            let msg = c.message;
            if let Ok(mut cur) = CUR.try_lock() {
                cur.2.pop();
            }
            with_state(|st| {
                if let Some(pos) = st.sent_stack.iter().rposition(|(m, _, _)| *m == msg) {
                    let (m, h, t) = st.sent_stack.remove(pos);
                    let ms = t.elapsed().as_secs_f64() * 1000.0;
                    if ms >= 30.0 {
                        let cls = class_of(st, h);
                        log(format!("[{:>8.3}s] 同步消息 {}（发给 {}）处理了 {:.0} ms", now_us() as f64 / 1e6, msg_name(m), cls, ms));
                    }
                }
            });
        }
        CallNextHookEx(0, code, w, l)
    }

    // ---------------- 调用栈采样（在采样线程上跑） ----------------
    type SymInitW = unsafe extern "system" fn(isize, *const u16, i32) -> i32;
    type SymFromAddrWFn = unsafe extern "system" fn(isize, u64, *mut u64, *mut u8) -> i32;
    type SymSetOpts = unsafe extern "system" fn(u32) -> u32;
    struct Symbolizer {
        process: isize,
        from_addr: Option<SymFromAddrWFn>,
        modules: HashMap<isize, String>,
    }
    impl Symbolizer {
        fn new() -> Self {
            let name: Vec<u16> = "dbghelp.dll\0".encode_utf16().collect();
            let process = unsafe { GetCurrentProcess() } as isize;
            let mut from_addr = None;
            unsafe {
                let h = LoadLibraryW(name.as_ptr());
                if h != 0 {
                    let init = GetProcAddress(h, b"SymInitializeW\0".as_ptr());
                    let from = GetProcAddress(h, b"SymFromAddrW\0".as_ptr());
                    let opts = GetProcAddress(h, b"SymSetOptions\0".as_ptr());
                    if !init.is_null() && !from.is_null() {
                        if !opts.is_null() {
                            // SYMOPT_UNDNAME | SYMOPT_DEFERRED_LOADS | SYMOPT_FAIL_CRITICAL_ERRORS | SYMOPT_NO_PROMPTS
                            (std::mem::transmute::<*mut c_void, SymSetOpts>(opts))(0x2 | 0x4 | 0x200 | 0x80000);
                        }
                        if (std::mem::transmute::<*mut c_void, SymInitW>(init))(process, std::ptr::null(), 1) != 0 {
                            from_addr = Some(std::mem::transmute::<*mut c_void, SymFromAddrWFn>(from));
                        }
                    }
                }
            }
            Symbolizer { process, from_addr, modules: HashMap::new() }
        }
        fn module(&mut self, addr: u64) -> (String, u64) {
            let mut h: isize = 0;
            // GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | UNCHANGED_REFCOUNT
            if unsafe { GetModuleHandleExW(0x4 | 0x2, addr as *const u16, &mut h) } == 0 || h == 0 {
                return ("?".into(), addr);
            }
            let name = self.modules.entry(h).or_insert_with(|| {
                let mut buf = [0u16; 260];
                let n = unsafe { GetModuleFileNameW(h, buf.as_mut_ptr(), 260) } as i32;
                let full = wide_to_string(&buf, n);
                full.rsplit('\\').next().unwrap_or(&full).to_string()
            });
            (name.clone(), addr - h as u64)
        }
        fn name(&mut self, addr: u64) -> String {
            let (module, off) = self.module(addr);
            if let Some(f) = self.from_addr {
                // SYMBOL_INFOW：头 88 字节（SizeOfStruct @0，MaxNameLen @0x50，NameLen @0x4C，Name @0x54）
                let mut buf = vec![0u8; 88 + 2 * 256];
                buf[0..4].copy_from_slice(&88u32.to_le_bytes());
                buf[0x50..0x54].copy_from_slice(&255u32.to_le_bytes());
                let mut disp = 0u64;
                if unsafe { f(self.process, addr, &mut disp, buf.as_mut_ptr()) } != 0 {
                    let len = u32::from_le_bytes(buf[0x4C..0x50].try_into().unwrap()).min(255) as usize;
                    let w: Vec<u16> = buf[0x54..0x54 + 2 * len].chunks(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
                    return format!("{module}!{}+0x{disp:x}", String::from_utf16_lossy(&w));
                }
            }
            format!("{module}+0x{off:x}")
        }
    }

    /// 暂停主线程 → 读寄存器 → 沿 x64 展开信息往上走 → 立刻恢复。暂停期间不分配内存、不拿锁。
    unsafe fn capture(thread: isize, out: &mut [u64; 40]) -> usize {
        if SuspendThread(thread) == u32::MAX {
            return 0;
        }
        let mut ctx = Context([0; 1232]);
        ctx.0[0x30..0x34].copy_from_slice(&0x0010_000Bu32.to_le_bytes()); // CONTEXT_FULL (AMD64)
        let mut n = 0;
        if GetThreadContext(thread, &mut ctx) != 0 {
            while n < out.len() {
                let rip = ctx.get(CTX_RIP);
                if rip == 0 {
                    break;
                }
                out[n] = rip;
                n += 1;
                let mut base = 0u64;
                let f = RtlLookupFunctionEntry(rip, &mut base, std::ptr::null_mut());
                if f.is_null() {
                    let rsp = ctx.get(CTX_RSP);
                    if rsp == 0 {
                        break;
                    }
                    ctx.set(CTX_RIP, *(rsp as *const u64));
                    ctx.set(CTX_RSP, rsp + 8);
                } else {
                    let mut hd: *mut c_void = std::ptr::null_mut();
                    let mut est = 0u64;
                    RtlVirtualUnwind(0, base, rip, f, &mut ctx, &mut hd, &mut est, std::ptr::null_mut());
                }
            }
        }
        ResumeThread(thread);
        n
    }

    pub fn start(hwnd: isize) {
        T0.get_or_init(Instant::now);
        let (tx, rx) = channel::<String>();
        let _ = LOG.set(Mutex::new(tx));
        // 写日志线程
        std::thread::spawn(move || {
            let mut f = crate::open_daily_log("uidiag");
            for line in rx {
                if let Some(f) = f.as_mut() {
                    let _ = writeln!(f, "{line}");
                    let _ = f.flush();
                }
            }
        });
        let tid = unsafe { GetCurrentThreadId() };
        // THREAD_SUSPEND_RESUME | THREAD_GET_CONTEXT | THREAD_QUERY_INFORMATION
        let thread = unsafe { OpenThread(0x0002 | 0x0008 | 0x0040, 0, tid) };
        let hooks = unsafe {
            [
                SetWindowsHookExW(WH_GETMESSAGE, getmsg_hook, 0, tid),
                SetWindowsHookExW(WH_CALLWNDPROC, callwnd_hook, 0, tid),
                SetWindowsHookExW(WH_CALLWNDPROCRET, callwndret_hook, 0, tid),
            ]
        };
        let _ = HOOKS.set(hooks);
        log(format!(
            "==== 主线程卡顿诊断开启 {}  主线程 {tid}  主窗口 0x{hwnd:x}  钩子 {:?}  线程句柄 {} ====",
            crate::record::chrono_like_now(),
            hooks.map(|h| h != 0),
            thread != 0
        ));

        // 发 WM_NULL 的线程：量主线程多久回应
        std::thread::spawn(move || loop {
            let start = now_us().max(1);
            PING_START_US.store(start, Ordering::SeqCst);
            let mut res = 0usize;
            unsafe { SendMessageTimeoutW(hwnd, 0, 0, 0, 0, 10_000, &mut res) };
            PING_START_US.store(0, Ordering::SeqCst);
            let ms = (now_us() - start) as f64 / 1000.0;
            if ms >= 50.0 {
                let samples = std::mem::take(&mut *SAMPLES.lock().unwrap());
                let mut s = format!("[{:>8.3}s] ⚠ 主线程卡住 {ms:.0} ms", start as f64 / 1e6);
                if samples.is_empty() {
                    s.push_str("（没来得及采样）");
                }
                for (i, smp) in samples.iter().enumerate() {
                    s.push_str(&format!("\n    采样{}：{smp}", i + 1));
                }
                log(s);
            } else {
                SAMPLES.lock().unwrap().clear();
            }
            std::thread::sleep(Duration::from_millis(20));
        });

        // 采样线程：主线程卡住超过 40ms 后，每 25ms 抓一次调用栈（最多 12 次）
        if thread != 0 {
            std::thread::spawn(move || {
                let mut sym = Symbolizer::new();
                let mut last = 0u64;
                let mut frames = [0u64; 40];
                loop {
                    std::thread::sleep(Duration::from_millis(10));
                    let ps = PING_START_US.load(Ordering::SeqCst);
                    let now = now_us();
                    if ps == 0 || now - ps < 40_000 || now - last < 25_000 {
                        continue;
                    }
                    if SAMPLES.lock().map(|s| s.len() >= 12).unwrap_or(true) {
                        continue;
                    }
                    last = now;
                    let (pm, ph, sent) = CUR.lock().map(|c| (c.0, c.1, c.2.clone())).unwrap_or((0, 0, vec![]));
                    let n = unsafe { capture(thread, &mut frames) };
                    let mut names: Vec<String> = Vec::new();
                    for &a in frames[..n].iter() {
                        let s = sym.name(a);
                        // 连着几层都在同一个系统 dll 里只留第一层，栈短一点好读
                        if names.last().map(|l: &String| l.split(['!', '+']).next() == s.split(['!', '+']).next() && !s.starts_with("transnote")).unwrap_or(false) {
                            continue;
                        }
                        names.push(s);
                        if names.len() >= 14 {
                            break;
                        }
                    }
                    let sent_s: Vec<String> = sent.iter().map(|m| msg_name(*m)).collect();
                    let line = format!(
                        "第 {:.0} ms｜刚取出的投递消息 {}（窗口 0x{ph:x}）｜正在处理的同步消息 [{}]｜栈：{}",
                        (now - ps) as f64 / 1000.0,
                        msg_name(pm),
                        sent_s.join(" > "),
                        names.join(" ← ")
                    );
                    if let Ok(mut s) = SAMPLES.lock() {
                        s.push(line);
                    }
                }
            });
        }
    }
}

/// 在 setup 末尾调用（主线程上）：只有设了 `TRANSNOTE_UI_DIAG=1` 才开启。
pub fn start_if_enabled(app: &tauri::App) {
    if std::env::var("TRANSNOTE_UI_DIAG").ok().as_deref() != Some("1") {
        return;
    }
    #[cfg(all(windows, target_arch = "x86_64"))]
    {
        use tauri::Manager;
        if let Some(w) = app.get_webview_window("main") {
            if let Ok(h) = w.hwnd() {
                imp::start(h.0 as isize);
                return;
            }
        }
        eprintln!("[uidiag] 找不到主窗口，诊断没开");
    }
    #[cfg(not(all(windows, target_arch = "x86_64")))]
    let _ = app;
}
