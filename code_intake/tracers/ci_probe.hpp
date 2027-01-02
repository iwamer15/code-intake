// code-intake の実行記録(C++)。記録用の写しにだけ置かれる。元のプロジェクトには入らない。
// 環境変数 CODE_INTAKE_TRACE_DIR があるときだけ、関数ごとの回数・時間・止まった場所を
// そのフォルダの native-<pid>-cpp.json に書き出す。無ければ何もしない。
// 1つの関数が長く続いても書き出せるように、見張りのスレッドを1本だけ動かす。
// C++11 で動くように、std::thread と std::mutex は使わない(MinGW の win32 スレッド対策)。
#ifndef CODE_INTAKE_CI_PROBE_HPP
#define CODE_INTAKE_CI_PROBE_HPP

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <typeinfo>
#ifdef _WIN32
#include <process.h>
// windows.h は min / max などのマクロが元のコードに影響するので、使う関数だけを宣言する
extern "C" __declspec(dllimport) void __stdcall Sleep(unsigned long);
#else
#include <pthread.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
// 古い glibc では -lpthread が要る。無くてもリンクできるようにし、そのときは見張りを動かさない
#pragma weak pthread_create
#pragma weak pthread_detach
#pragma weak pthread_sigmask
#endif
#endif

#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable : 4996)
#endif

namespace ci_probe {

static const int N = /*__N__*/1;
static const int DEPTH = 512;
static const int SLOTS = 32;                   // 同時に見張れるスレッドの数
typedef std::chrono::steady_clock Clock;

struct Frame {
    std::atomic<int> id;
    std::atomic<unsigned long long> child;     // 呼び出した先で使った時間(ナノ秒)
    std::atomic<unsigned long long> t0;        // 入った時刻(ナノ秒)
};

// 重なっている処理。見張りのスレッドからも読む
struct Stack {
    std::atomic<int> used;
    std::atomic<int> depth;
    Frame f[DEPTH];
};

struct Data {
    std::atomic<unsigned long long> calls[N];
    std::atomic<unsigned long long> incl[N];   // ナノ秒
    std::atomic<unsigned long long> self[N];
    std::atomic<long long> last;               // 最後に書き出した時刻(ミリ秒)
    std::atomic<int> exc_site;                 // 止まった処理(-1 なら無し)
    std::atomic_flag writing;
    std::atomic<bool> done;
    unsigned long long run_incl[N];            // まだ終わっていない処理の分。writing を持つ間だけ使う
    unsigned long long run_self[N];
    Stack pool[SLOTS];
    char exc_type[128];
    char exc_msg[512];
    char path[1024];
    int state;                                 // 0 未確認 1 記録する 2 記録しない
};

inline Data& data() {
    static Data d;
    return d;
}

inline Clock::time_point& origin() {
    static Clock::time_point t = Clock::now();
    return t;
}

inline unsigned long long now_ns() {
    return (unsigned long long)std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - origin()).count();
}

inline Stack*& current() {
    static thread_local Stack* s = 0;
    return s;
}

// いちばん外側の処理に入るときに場所を借り、出るときに返す。借りられなければ自分だけの場所を使う
inline Stack& stack() {
    Stack*& s = current();
    if (s) return *s;
    Data& d = data();
    for (int i = 0; i < SLOTS; ++i) {
        int no = 0;
        if (d.pool[i].used.load() == 0 && d.pool[i].used.compare_exchange_strong(no, 1)) {
            d.pool[i].depth.store(0);
            s = &d.pool[i];
            return *s;
        }
    }
    static thread_local Stack own;
    s = &own;
    return *s;
}

inline void pause_ms(int ms) {
#ifdef _WIN32
    ::Sleep((unsigned long)ms);
#else
    struct timespec t;
    t.tv_sec = ms / 1000;
    t.tv_nsec = (long)(ms % 1000) * 1000000L;
    nanosleep(&t, 0);
#endif
}

inline long long now_ms() {
    return (long long)std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - origin()).count();
}

inline void put_text(std::FILE* f, const char* s) {
    std::fputc('"', f);
    for (; *s; ++s) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') { std::fputc('\\', f); std::fputc(c, f); }
        else if (c < 0x20) std::fprintf(f, "\\u%04x", c);
        else std::fputc(c, f);
    }
    std::fputc('"', f);
}

// まだ終わっていない処理の、ここまでの時間を数える
inline void add_running(Data& d) {
    for (int i = 0; i < N; ++i) d.run_incl[i] = d.run_self[i] = 0;
    unsigned long long now = now_ns();
    for (int k = 0; k < SLOTS; ++k) {
        Stack& s = d.pool[k];
        if (!s.used.load()) continue;
        int n = s.depth.load() < DEPTH ? s.depth.load() : DEPTH;
        unsigned long long below = 0;
        for (int i = n - 1; i >= 0; --i) {
            int id = s.f[i].id.load();
            unsigned long long t0 = s.f[i].t0.load(), used = s.f[i].child.load() + below;
            unsigned long long all = now > t0 ? now - t0 : 0;
            bool outer = true;
            for (int j = 0; j < i; ++j)
                if (s.f[j].id.load() == id) { outer = false; break; }
            if (outer) d.run_incl[id] += all;
            d.run_self[id] += all > used ? all - used : 0;
            below = all;
        }
    }
}

// last: 取りこぼせない書き出し。見張りやほかのスレッドが書いていれば、少し待つ
inline void write(bool done, bool last) {
    Data& d = data();
    if (d.state != 1) return;
    for (int tries = 0; d.writing.test_and_set(); ++tries) {
        if (!last || tries > 500) return;
        pause_ms(1);
    }
    if (done) d.done.store(true);
    else if (d.done.load()) { d.writing.clear(); return; }   // 終わりの記録を上書きしない
    add_running(d);
    char tmp[1100];
    std::snprintf(tmp, sizeof tmp, "%s.tmp", d.path);
    std::FILE* f = std::fopen(tmp, "wb");
    if (f) {
        std::fprintf(f, "{\"lang\":\"cpp\",\"t\":%.3f,\"done\":%s,\"fn\":[", now_ms() / 1000.0, done ? "true" : "false");
        bool first = true;
        for (int i = 0; i < N; ++i) {
            unsigned long long c = d.calls[i].load();
            if (!c) continue;
            std::fprintf(f, "%s[%d,%llu,%.1f,%.1f]", first ? "" : ",", i, c,
                         (d.incl[i].load() + d.run_incl[i]) / 1e6, (d.self[i].load() + d.run_self[i]) / 1e6);
            first = false;
        }
        std::fprintf(f, "],\"stack\":[");
        // 先に動き始めたスレッド(たいていは main)の、いまの重なりを残す
        for (int k = 0; k < SLOTS && !done; ++k) {
            Stack& s = d.pool[k];
            int n = s.used.load() ? s.depth.load() : 0;
            if (n <= 0) continue;
            for (int i = 0; i < n && i < DEPTH; ++i) std::fprintf(f, "%s%d", i ? "," : "", s.f[i].id.load());
            break;
        }
        std::fprintf(f, "]");
        if (d.exc_site.load() >= 0) {
            std::fprintf(f, ",\"exc\":{\"site\":%d,\"type\":", d.exc_site.load());
            put_text(f, d.exc_type);
            std::fprintf(f, ",\"msg\":");
            put_text(f, d.exc_msg);
            std::fprintf(f, "}");
        }
        std::fprintf(f, "}");
        std::fclose(f);
#ifdef _WIN32
        std::remove(d.path);          // Windows の rename は置き換えないため
#endif
        std::rename(tmp, d.path);
    }
    d.last.store(now_ms());
    d.writing.clear();
}

inline void stopped(const char* type, const char* msg) {
    Data& d = data();
    if (d.state != 1 || d.exc_site.load() >= 0) return;
    Stack* s = current();
    int n = s ? s->depth.load() : 0;
    int site = n > 0 ? s->f[(n < DEPTH ? n : DEPTH) - 1].id.load() : 0;
    std::snprintf(d.exc_type, sizeof d.exc_type, "%s", type);
    std::snprintf(d.exc_msg, sizeof d.exc_msg, "%s", msg);
    d.exc_site.store(site);
    write(false, true);
}

inline std::terminate_handler& previous() {
    static std::terminate_handler h = 0;
    return h;
}

inline void on_terminate() {
    std::exception_ptr p = std::current_exception();
    if (p) {
        try {
            std::rethrow_exception(p);
        } catch (const std::exception& e) {
            stopped(typeid(e).name(), e.what());
        } catch (...) {
            stopped("exception", "");
        }
    } else {
        stopped("terminate", "");
    }
    if (previous()) previous()();
    std::abort();
}

inline void on_signal(int sig) {
    // 書き出しは試せる範囲で行う
    stopped(sig == SIGSEGV ? "SIGSEGV" : sig == SIGFPE ? "SIGFPE" : "SIGABRT",
            sig == SIGSEGV ? "memory access violation" : sig == SIGFPE ? "arithmetic error" : "abort");
    std::signal(sig, SIG_DFL);
    std::raise(sig);
}

inline void at_exit() { write(true, true); }

// 関数の出入りがなくても、0.3秒ごとに書き出す
inline void watch_loop() {
    Data& d = data();
    while (!d.done.load()) {
        pause_ms(100);
        if (now_ms() - d.last.load() >= 300) write(false, false);
    }
}

#ifdef _WIN32
inline void __cdecl watch(void*) { watch_loop(); }
inline void start_watch() { _beginthread(watch, 0, 0); }
#else
inline void* watch(void*) { watch_loop(); return 0; }
inline void start_watch() {
#ifdef __linux__
    if (!pthread_create || !pthread_detach || !pthread_sigmask) return;
#endif
    // 元のプログラムが受け取るはずのシグナルを、見張りが横取りしないようにする
    sigset_t all, old;
    sigfillset(&all);
    if (pthread_sigmask(SIG_SETMASK, &all, &old)) return;
    pthread_t t;
    if (!pthread_create(&t, 0, watch, 0)) pthread_detach(t);
    pthread_sigmask(SIG_SETMASK, &old, 0);
}
#endif

inline bool enabled() {
    Data& d = data();
    if (d.state) return d.state == 1;
    static std::atomic_flag once = ATOMIC_FLAG_INIT;
    if (once.test_and_set()) return d.state == 1;     // ほかのスレッドが準備中
    const char* dir = std::getenv("CODE_INTAKE_TRACE_DIR");
    if (!dir || !*dir) { d.state = 2; return false; }
#ifdef _WIN32
    int pid = _getpid();
#else
    int pid = (int)getpid();
#endif
    std::snprintf(d.path, sizeof d.path, "%s/native-%d-cpp.json", dir, pid);
    d.exc_site.store(-1);
    d.writing.clear();
    origin();
    previous() = std::set_terminate(on_terminate);
    std::signal(SIGSEGV, on_signal);
    std::signal(SIGFPE, on_signal);
    std::atexit(at_exit);
    d.state = 1;
    start_watch();
    return true;
}

class Guard {
public:
    explicit Guard(int id) : id_(id), on_(enabled()), outer_(true), t0_(0) {
        if (!on_) return;
        Data& d = data();
        d.calls[id].fetch_add(1);
        Stack& s = stack();
        int n = s.depth.load();
        for (int i = 0; i < n && i < DEPTH; ++i)
            if (s.f[i].id.load() == id) { outer_ = false; break; }
        t0_ = now_ns();
        if (n < DEPTH) { s.f[n].id.store(id); s.f[n].child.store(0); s.f[n].t0.store(t0_); }
        s.depth.store(n + 1);
        if (now_ms() - d.last.load() >= 300) write(false, false);
    }
    ~Guard() {
        if (!on_) return;
        unsigned long long dt = now_ns() - t0_;
        Data& d = data();
        Stack& s = stack();
        int n = s.depth.load() - 1;
        unsigned long long child = n < DEPTH ? s.f[n].child.load() : 0;
        s.depth.store(n);
        if (outer_) d.incl[id_].fetch_add(dt);
        d.self[id_].fetch_add(dt > child ? dt - child : 0);
        if (n > 0 && n <= DEPTH) s.f[n - 1].child.fetch_add(dt);
        if (n == 0) { current() = 0; s.used.store(0); }
        if (now_ms() - d.last.load() >= 300) write(false, false);
    }

private:
    Guard(const Guard&);
    Guard& operator=(const Guard&);
    int id_;
    bool on_;
    bool outer_;
    unsigned long long t0_;
};

}  // namespace ci_probe

#ifdef _MSC_VER
#pragma warning(pop)
#endif

#endif
