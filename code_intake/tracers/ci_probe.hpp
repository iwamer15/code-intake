// code-intake の実行記録(C++)。記録用の写しにだけ置かれる。元のプロジェクトには入らない。
// 環境変数 CODE_INTAKE_TRACE_DIR があるときだけ、関数ごとの回数・時間・止まった場所を
// そのフォルダの native-<pid>-cpp.json に書き出す。無ければ何もしない。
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
#else
#include <unistd.h>
#endif

#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable : 4996)
#endif

namespace ci_probe {

static const int N = /*__N__*/1;
static const int DEPTH = 512;
typedef std::chrono::steady_clock Clock;

struct Data {
    std::atomic<unsigned long long> calls[N];
    std::atomic<unsigned long long> incl[N];   // ナノ秒
    std::atomic<unsigned long long> self[N];
    std::atomic<long long> last;               // 最後に書き出した時刻(ミリ秒)
    std::atomic<int> exc_site;                 // 止まった処理(-1 なら無し)
    std::atomic_flag writing;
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

struct Frame {
    int id;
    unsigned long long child;
};

inline Frame* frames() {
    static thread_local Frame f[DEPTH];
    return f;
}

inline int& depth() {
    static thread_local int d = 0;
    return d;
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

inline void write(bool done) {
    Data& d = data();
    if (d.state != 1 || d.writing.test_and_set()) return;
    char tmp[1100];
    std::snprintf(tmp, sizeof tmp, "%s.tmp", d.path);
    std::FILE* f = std::fopen(tmp, "wb");
    if (f) {
        std::fprintf(f, "{\"lang\":\"cpp\",\"t\":%.3f,\"done\":%s,\"fn\":[", now_ms() / 1000.0, done ? "true" : "false");
        bool first = true;
        for (int i = 0; i < N; ++i) {
            unsigned long long c = d.calls[i].load();
            if (!c) continue;
            std::fprintf(f, "%s[%d,%llu,%.1f,%.1f]", first ? "" : ",", i, c, d.incl[i].load() / 1e6, d.self[i].load() / 1e6);
            first = false;
        }
        std::fprintf(f, "],\"stack\":[");
        int n = depth() < DEPTH ? depth() : DEPTH;
        for (int i = 0; i < n && !done; ++i) std::fprintf(f, "%s%d", i ? "," : "", frames()[i].id);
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
        std::remove(d.path);          // Windows の rename は置き換えないため
        std::rename(tmp, d.path);
    }
    d.last.store(now_ms());
    d.writing.clear();
}

inline void stopped(const char* type, const char* msg) {
    Data& d = data();
    if (d.state != 1 || d.exc_site.load() >= 0) return;
    int n = depth();
    int site = n > 0 && n <= DEPTH ? frames()[n - 1].id : (n > DEPTH ? frames()[DEPTH - 1].id : 0);
    std::snprintf(d.exc_type, sizeof d.exc_type, "%s", type);
    std::snprintf(d.exc_msg, sizeof d.exc_msg, "%s", msg);
    d.exc_site.store(site);
    write(false);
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

inline void at_exit() { write(true); }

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
    return true;
}

class Guard {
public:
    explicit Guard(int id) : id_(id), on_(enabled()), outer_(true) {
        if (!on_) return;
        Data& d = data();
        d.calls[id].fetch_add(1);
        int& n = depth();
        Frame* f = frames();
        for (int i = 0; i < n && i < DEPTH; ++i)
            if (f[i].id == id) { outer_ = false; break; }
        if (n < DEPTH) { f[n].id = id; f[n].child = 0; }
        ++n;
        t0_ = Clock::now();
        if (now_ms() - d.last.load() >= 300) write(false);
    }
    ~Guard() {
        if (!on_) return;
        unsigned long long dt = (unsigned long long)std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - t0_).count();
        Data& d = data();
        int& n = depth();
        Frame* f = frames();
        --n;
        unsigned long long child = n < DEPTH ? f[n].child : 0;
        if (outer_) d.incl[id_].fetch_add(dt);
        d.self[id_].fetch_add(dt > child ? dt - child : 0);
        if (n > 0 && n <= DEPTH) f[n - 1].child += dt;
        if (now_ms() - d.last.load() >= 300) write(false);
    }

private:
    Guard(const Guard&);
    Guard& operator=(const Guard&);
    int id_;
    bool on_;
    bool outer_;
    Clock::time_point t0_;
};

}  // namespace ci_probe

#ifdef _MSC_VER
#pragma warning(pop)
#endif

#endif
