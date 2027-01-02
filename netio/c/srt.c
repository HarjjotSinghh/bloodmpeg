// The optional libsrt 1.5 C ABI. SRT sockets are library IDs, never OS file
// descriptors. Keep the library loaded while its background workers run.
#include <stddef.h>
#include <stdint.h>

enum { MISSING = 5, CONNECT_FAILED = 6, SEND_FAILED = 7, BAD_ADDRESS = 8 };

#ifdef __linux__
#include <arpa/inet.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

// Public SRT_SOCKOPT values. The default transmission type is live.
enum { SRT_CONNECTED = 5 };
enum { LINGER = 7, SNDTIMEO = 13, SNDDATA = 19, SENDER = 21, CONNTIMEO = 36, PEERLATENCY = 44 };
static struct {
    int (*startup)(void);
    int (*cleanup)(void);
    int (*create_socket)(void);
    int (*setsockflag)(int, int, const void *, int);
    int (*getsockflag)(int, int, void *, int *);
    int (*getsockstate)(int);
    int (*connect)(int, const struct sockaddr *, int);
    int (*sendmsg)(int, const char *, int, int, int);
    int (*close)(int);
    int ready;
} api;
static pthread_once_t once = PTHREAD_ONCE_INIT;

static void stop_srt(void) { api.cleanup(); }

static void load_srt(void) {
#if defined(__x86_64__)
    const char *path = "/usr/lib/x86_64-linux-gnu/libsrt-gnutls.so.1.5";
#elif defined(__aarch64__)
    const char *path = "/usr/lib/aarch64-linux-gnu/libsrt-gnutls.so.1.5";
#else
    const char *path = NULL;
#endif
    if (!path) return;
    void *lib = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!lib) return;
#define LOAD(name) if (!(api.name = dlsym(lib, "srt_" #name))) { dlclose(lib); return; }
    LOAD(startup)
    LOAD(cleanup)
    LOAD(create_socket)
    LOAD(setsockflag)
    LOAD(getsockflag)
    LOAD(getsockstate)
    LOAD(connect)
    LOAD(sendmsg)
    LOAD(close)
#undef LOAD
    if (api.startup() != 0) return;
    if (atexit(stop_srt) != 0) { api.cleanup(); return; }
    api.ready = 1;
}

uint32_t bmpeg_sock_srt_open(const uint8_t *host, size_t length, uint64_t port,
                             uint64_t connect_ms, uint64_t send_ms, uint64_t *handle) {
    // Numeric addresses avoid an unbounded DNS lookup before the handshake.
    char name[INET6_ADDRSTRLEN];
    if (!length || length >= sizeof name || !port || port > 65535) return BAD_ADDRESS;
    memcpy(name, host, length);
    name[length] = 0;
    struct sockaddr_in v4 = { .sin_family = AF_INET, .sin_port = htons(port) };
    struct sockaddr_in6 v6 = { .sin6_family = AF_INET6, .sin6_port = htons(port) };
    const struct sockaddr *addr;
    int size;
    if (inet_pton(AF_INET, name, &v4.sin_addr) == 1) {
        addr = (const struct sockaddr *)&v4;
        size = sizeof v4;
    } else if (inet_pton(AF_INET6, name, &v6.sin6_addr) == 1) {
        addr = (const struct sockaddr *)&v6;
        size = sizeof v6;
    } else return BAD_ADDRESS;
    pthread_once(&once, load_srt);
    if (!api.ready) return MISSING;
    int s = api.create_socket();
    if (s < 0) return CONNECT_FAILED;
    int sender = 1, connect_wait = (int)connect_ms, send_wait = (int)send_ms;
    // Socket.finish owns the bounded wait. Error paths must not linger.
    struct linger off = { 0, 0 };
    if (api.setsockflag(s, LINGER, &off, sizeof off) ||
        api.setsockflag(s, SENDER, &sender, sizeof sender) ||
        api.setsockflag(s, CONNTIMEO, &connect_wait, sizeof connect_wait) ||
        api.setsockflag(s, SNDTIMEO, &send_wait, sizeof send_wait) ||
        api.connect(s, addr, size)) {
        api.close(s);
        return CONNECT_FAILED;
    }
    *handle = (uint64_t)s;
    return 0;
}

uint32_t bmpeg_sock_srt_write(uint64_t handle, const uint8_t *data, size_t length) {
    return api.sendmsg((int)handle, (const char *)data, (int)length, -1, 1) == (int)length ? 0 : SEND_FAILED;
}

int32_t bmpeg_sock_srt_status(uint64_t handle, uint32_t latency) {
    // A broken connection can report zero queued packets. Check state
    // after the query, including when the query itself failed.
    int s = (int)handle, value = 0, size = sizeof value;
    int result = api.getsockflag(s, latency ? PEERLATENCY : SNDDATA, &value, &size);
    if (api.getsockstate(s) != SRT_CONNECTED) return -2;
    if (result || size != (int)sizeof value || value < 0) return -1;
    return value;
}

void bmpeg_sock_srt_close(uint64_t handle) { api.close((int)handle); }
#else
uint32_t bmpeg_sock_srt_open(const uint8_t *host, size_t length, uint64_t port,
                             uint64_t connect_ms, uint64_t send_ms, uint64_t *handle) {
    (void)host; (void)length; (void)port; (void)connect_ms; (void)send_ms; (void)handle;
    return MISSING;
}
uint32_t bmpeg_sock_srt_write(uint64_t handle, const uint8_t *data, size_t length) {
    (void)handle; (void)data; (void)length;
    return MISSING;
}
int32_t bmpeg_sock_srt_status(uint64_t handle, uint32_t latency) { (void)handle; (void)latency; return -1; }
void bmpeg_sock_srt_close(uint64_t handle) { (void)handle; }
#endif
