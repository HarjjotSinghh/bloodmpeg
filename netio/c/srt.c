// The optional libsrt 1.5 C ABI. SRT sockets are library IDs, never OS file
// descriptors. Keep the library loaded while its background workers run.
#include <stddef.h>
#include <stdint.h>

enum { MISSING = 5, CONNECT_FAILED = 6, SEND_FAILED = 7, BAD_ADDRESS = 8, RECEIVE_FAILED = 9, SHORT_BUFFER = 10, LISTEN_FAILED = 11, ACCEPT_TIMEOUT = 12 };

#ifdef __linux__
#include <arpa/inet.h>
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

// Public SRT_SOCKOPT values. The default transmission type is live.
enum { SRT_CONNECTED = 5, SRT_ECONNLOST = 2001, SRT_EASYNCRCV = 6002, SRT_ETIMEOUT = 6003 };
enum { SOCK_TIMEOUT = 3, SOCK_END = 4, RCVTIMEO = 14, TSBPDMODE = 22 };
enum { LINGER = 7, SNDTIMEO = 13, SNDDATA = 19, SENDER = 21, CONNTIMEO = 36, PEERLATENCY = 44 };
enum { RCVSYN = 2, SRT_IN = 1, SRT_ERR = 8 };
struct srt_event { int fd, events; };
static struct {
    int (*startup)(void);
    int (*cleanup)(void);
    int (*create_socket)(void);
    int (*setsockflag)(int, int, const void *, int);
    int (*getsockflag)(int, int, void *, int *);
    int (*getsockstate)(int);
    int (*connect)(int, const struct sockaddr *, int);
    int (*bind)(int, const struct sockaddr *, int);
    int (*listen)(int, int);
    int (*accept)(int, struct sockaddr *, int *);
    int (*epoll_create)(void);
    int (*epoll_add_usock)(int, int, const int *);
    int (*epoll_uwait)(int, struct srt_event *, int, int64_t);
    int (*epoll_release)(int);
    int (*sendmsg)(int, const char *, int, int, int);
    int (*recvmsg)(int, char *, int);
    int (*getlasterror)(int *);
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
    LOAD(bind)
    LOAD(listen)
    LOAD(accept)
    LOAD(epoll_create)
    LOAD(epoll_add_usock)
    LOAD(epoll_uwait)
    LOAD(epoll_release)
    LOAD(sendmsg)
    LOAD(recvmsg)
    LOAD(getlasterror)
    LOAD(close)
#undef LOAD
    if (api.startup() != 0) return;
    if (atexit(stop_srt) != 0) { api.cleanup(); return; }
    api.ready = 1;
}

// RCVTIMEO bounds reads, not accept. Wait once on an SRT poll set and
// keep accept itself nonblocking even if the pending caller disappears.
static uint32_t accept_one(int s, const struct sockaddr *addr, int size, int timeout, int io_ms, int receive, uint64_t *handle) {
    int off = 0, on = 1, events = SRT_IN | SRT_ERR;
    if (api.setsockflag(s, RCVSYN, &off, sizeof off) ||
        api.bind(s, addr, size) || api.listen(s, 1)) return LISTEN_FAILED;
    int poll = api.epoll_create();
    if (poll < 0) return LISTEN_FAILED;
    struct srt_event ready = { 0 };
    int count = -1;
    if (!api.epoll_add_usock(poll, s, &events))
        count = api.epoll_uwait(poll, &ready, 1, timeout);
    int expired = count == 0 || (count < 0 && api.getlasterror(NULL) == SRT_ETIMEOUT);
    api.epoll_release(poll);
    if (expired) return ACCEPT_TIMEOUT;
    if (count != 1 || ready.fd != s || !(ready.events & SRT_IN)) return LISTEN_FAILED;
    int peer = api.accept(s, NULL, NULL);
    if (peer < 0) return LISTEN_FAILED;
    if (api.setsockflag(peer, RCVSYN, &on, sizeof on) ||
        api.setsockflag(peer, receive ? RCVTIMEO : SNDTIMEO, &io_ms, sizeof io_ms)) {
        api.close(peer);
        return LISTEN_FAILED;
    }
    *handle = (uint64_t)peer;
    return 0;
}

uint32_t bmpeg_sock_srt_open(const uint8_t *host, size_t length, uint64_t port,
                             uint64_t connect_ms, uint64_t io_ms, uint32_t mode, uint64_t *handle) {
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
    // 0 and 1 call out (send, receive). 2 and 3 accept a peer (receive, send).
    int receive = mode == 1 || mode == 2;
    int listen = mode == 2 || mode == 3;
    int sender = !receive, connect_wait = (int)connect_ms, wait = (int)io_ms;
    // A file publisher can close as soon as it sends the last message.
    // Read in order without holding the tail for a playback clock.
    int playback = 0;
    // Socket.finish owns the bounded wait. Error paths must not linger.
    struct linger off = { 0, 0 };
    if (api.setsockflag(s, LINGER, &off, sizeof off) ||
        api.setsockflag(s, SENDER, &sender, sizeof sender) ||
        (receive && api.setsockflag(s, TSBPDMODE, &playback, sizeof playback)) ||
        api.setsockflag(s, CONNTIMEO, &connect_wait, sizeof connect_wait) ||
        api.setsockflag(s, receive ? RCVTIMEO : SNDTIMEO, &wait, sizeof wait) ||
        (!listen && api.connect(s, addr, size))) {
        api.close(s);
        return CONNECT_FAILED;
    }
    if (listen) {
        uint32_t result = accept_one(s, addr, size, connect_wait, wait, receive, handle);
        api.close(s);
        return result;
    }
    *handle = (uint64_t)s;
    return 0;
}

uint32_t bmpeg_sock_srt_read(uint64_t handle, uint8_t *data, size_t length, uint64_t wait_ms, uint64_t *got) {
    int s = (int)handle, wait = (int)wait_ms;
    *got = 0;
    if (api.setsockflag(s, RCVTIMEO, &wait, sizeof wait) && api.getsockstate(s) == SRT_CONNECTED)
        return RECEIVE_FAILED;
    // Live recvmsg requires room for a full payload even for short messages.
    // Never return a truncated datagram as a successful read.
    char scratch[1500];
    char *dst = length < sizeof scratch ? scratch : (char *)data;
    int n = api.recvmsg(s, dst, sizeof scratch);
    if (n < 0) {
        int error = api.getlasterror(NULL);
        if (error == SRT_ECONNLOST) return SOCK_END;
        if (error == SRT_EASYNCRCV || error == SRT_ETIMEOUT) return SOCK_TIMEOUT;
        return RECEIVE_FAILED;
    }
    if (!n) return SOCK_END;
    if ((size_t)n > length) return SHORT_BUFFER;
    if (dst == scratch) memcpy(data, scratch, (size_t)n);
    *got = (uint64_t)n;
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
                             uint64_t connect_ms, uint64_t io_ms, uint32_t mode, uint64_t *handle) {
    (void)host; (void)length; (void)port; (void)connect_ms; (void)io_ms; (void)mode; (void)handle;
    return MISSING;
}
uint32_t bmpeg_sock_srt_read(uint64_t handle, uint8_t *data, size_t length, uint64_t wait_ms, uint64_t *got) {
    (void)handle; (void)data; (void)length; (void)wait_ms;
    *got = 0;
    return MISSING;
}
uint32_t bmpeg_sock_srt_write(uint64_t handle, const uint8_t *data, size_t length) {
    (void)handle; (void)data; (void)length;
    return MISSING;
}
int32_t bmpeg_sock_srt_status(uint64_t handle, uint32_t latency) { (void)handle; (void)latency; return -1; }
void bmpeg_sock_srt_close(uint64_t handle) { (void)handle; }
#endif
