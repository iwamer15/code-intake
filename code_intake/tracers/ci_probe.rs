// code-intake の実行記録(Rust)。記録用の写しにだけ置かれる。元のプロジェクトには入らない。
// 環境変数 CODE_INTAKE_TRACE_DIR があるときだけ、関数ごとの回数・時間・止まった場所を
// そのフォルダの native-<pid>-<TAG>.json に書き出す。無ければ何もしない。
// unsafe は使わない。Rust 1.63 以降で動く。
#![allow(warnings)]

use std::cell::RefCell;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicU8, Ordering};
use std::sync::Mutex;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const N: usize = /*__N__*/1;
const TAG: &str = "/*__TAG__*/";
const MAIN: usize = /*__MAIN__*/usize::MAX;
const Z: AtomicU64 = AtomicU64::new(0);
static CALLS: [AtomicU64; N] = [Z; N];
static INCL: [AtomicU64; N] = [Z; N];
static SELF_: [AtomicU64; N] = [Z; N];
static LAST: AtomicU64 = AtomicU64::new(0);
static STATE: AtomicU8 = AtomicU8::new(0);
static WRITING: AtomicBool = AtomicBool::new(false);
static PATH: Mutex<String> = Mutex::new(String::new());
static EXC: Mutex<String> = Mutex::new(String::new());
static START: AtomicU64 = AtomicU64::new(0);

thread_local! {
    static STACK: RefCell<Vec<(usize, u64)>> = RefCell::new(Vec::new());
}

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis() as u64).unwrap_or(0)
}

fn text(s: &str) -> String {
    let mut o = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            c if (c as u32) < 0x20 => o.push_str(&format!("\\u{:04x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push('"');
    o
}

fn write(done: bool) {
    if STATE.load(Ordering::Relaxed) != 1 || WRITING.swap(true, Ordering::Acquire) {
        return;
    }
    let mut o = String::with_capacity(256);
    o.push_str(&format!("{{\"lang\":\"rust\",\"t\":{:.3},\"done\":{},\"fn\":[",
        now_ms().saturating_sub(START.load(Ordering::Relaxed)) as f64 / 1000.0, done));
    let mut first = true;
    for i in 0..N {
        let c = CALLS[i].load(Ordering::Relaxed);
        if c == 0 {
            continue;
        }
        o.push_str(&format!("{}[{},{},{:.1},{:.1}]", if first { "" } else { "," }, i, c,
            INCL[i].load(Ordering::Relaxed) as f64 / 1e6, SELF_[i].load(Ordering::Relaxed) as f64 / 1e6));
        first = false;
    }
    o.push_str("],\"stack\":[");
    if !done {
        let ids: Vec<String> = STACK.try_with(|s| s.try_borrow().map(|v| v.iter().map(|x| x.0.to_string()).collect()).unwrap_or_default()).unwrap_or_default();
        o.push_str(&ids.join(","));
    }
    o.push(']');
    if let Ok(e) = EXC.lock() {
        if !e.is_empty() {
            o.push_str(",\"exc\":");
            o.push_str(&e);
        }
    }
    o.push('}');
    if let Ok(p) = PATH.lock() {
        let tmp = format!("{}.tmp", p);
        if std::fs::write(&tmp, o.as_bytes()).is_ok() {
            let _ = std::fs::rename(&tmp, p.as_str());
        }
    }
    LAST.store(now_ms(), Ordering::Relaxed);
    WRITING.store(false, Ordering::Release);
}

fn enabled() -> bool {
    match STATE.load(Ordering::Relaxed) {
        1 => return true,
        2 => return false,
        _ => {}
    }
    let dir = match std::env::var("CODE_INTAKE_TRACE_DIR") {
        Ok(d) if !d.is_empty() => d,
        _ => {
            STATE.store(2, Ordering::Relaxed);
            return false;
        }
    };
    if let Ok(mut p) = PATH.lock() {
        if p.is_empty() {
            *p = format!("{}/native-{}-{}.json", dir, std::process::id(), TAG);
            START.store(now_ms(), Ordering::Relaxed);
            let prev = std::panic::take_hook();
            std::panic::set_hook(Box::new(move |info| {
                let msg = if let Some(s) = info.payload().downcast_ref::<&str>() {
                    s.to_string()
                } else if let Some(s) = info.payload().downcast_ref::<String>() {
                    s.clone()
                } else {
                    String::new()
                };
                let site = STACK.try_with(|s| s.try_borrow().ok().and_then(|v| v.last().map(|x| x.0))).ok().flatten();
                let (file, line) = info.location().map(|l| (l.file().to_string(), l.line())).unwrap_or_default();
                if let Ok(mut e) = EXC.lock() {
                    if e.is_empty() {
                        *e = format!("{{\"type\":\"panic\",\"msg\":{},\"file\":{},\"line\":{},\"site\":{}}}",
                            text(&msg), text(&file), line, site.map(|s| s.to_string()).unwrap_or_else(|| "null".to_string()));
                    }
                }
                write(false);
                prev(info);
            }));
        }
    }
    STATE.store(1, Ordering::Relaxed);
    true
}

pub struct Guard {
    id: usize,
    on: bool,
    outer: bool,
    t0: Instant,
}

pub fn enter(id: usize) -> Guard {
    let t0 = Instant::now();
    if !enabled() {
        return Guard { id, on: false, outer: false, t0 };
    }
    CALLS[id].fetch_add(1, Ordering::Relaxed);
    let outer = STACK
        .try_with(|s| {
            let mut v = s.borrow_mut();
            let outer = !v.iter().any(|x| x.0 == id);
            v.push((id, 0));
            outer
        })
        .unwrap_or(true);
    if now_ms().saturating_sub(LAST.load(Ordering::Relaxed)) >= 300 {
        write(false);
    }
    Guard { id, on: true, outer, t0: Instant::now() }
}

impl Drop for Guard {
    fn drop(&mut self) {
        if !self.on {
            return;
        }
        let dt = self.t0.elapsed().as_nanos() as u64;
        let (child, empty) = STACK
            .try_with(|s| {
                let mut v = s.borrow_mut();
                let child = v.pop().map(|x| x.1).unwrap_or(0);
                if let Some(p) = v.last_mut() {
                    p.1 += dt;
                }
                (child, v.is_empty())
            })
            .unwrap_or((0, true));
        if self.outer {
            INCL[self.id].fetch_add(dt, Ordering::Relaxed);
        }
        SELF_[self.id].fetch_add(dt.saturating_sub(child), Ordering::Relaxed);
        if empty && self.id == MAIN {
            write(true);
        } else if empty || now_ms().saturating_sub(LAST.load(Ordering::Relaxed)) >= 300 {
            write(false);
        }
    }
}
