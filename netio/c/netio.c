// Blocking sockets with time limits for src/netio.blood, which has the parsing and the protocols.
#define _GNU_SOURCE
#include <stddef.h>
#include <stdint.h>

// Codes shared with src/netio.blood. Larger ones are an errno plus SOCK_ERRNO.
enum { SOCK_OK = 0, SOCK_UNSUPPORTED = 1, SOCK_NAME = 2, SOCK_TIMEOUT = 3, SOCK_END = 4, SOCK_ERRNO = 1000 };
// What to open.
enum { OPEN_TCP = 1, OPEN_LISTEN = 2, OPEN_RECEIVE = 4 };

#if defined(__APPLE__) || defined(__linux__)

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#ifndef MSG_NOSIGNAL
#define MSG_NOSIGNAL 0
#endif

static uint32_t sock_error(void) { return SOCK_ERRNO + (uint32_t)errno; }

static int64_t sock_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

// Waits until the socket is ready for `events`.
static uint32_t sock_wait(int fd, short events, uint64_t timeout_ms) {
    int64_t end = sock_now() + (int64_t)timeout_ms;
    for (;;) {
        int64_t left = end - sock_now();
        struct pollfd p = { fd, events, 0 };
        int n = poll(&p, 1, left > 0 ? (int)left : 0);
        if (n > 0) return SOCK_OK;
        if (n == 0) return SOCK_TIMEOUT;
        if (errno != EINTR) return sock_error();
    }
}

static int sock_is_multicast(const struct sockaddr *a) {
    if (a->sa_family == AF_INET) return IN_MULTICAST(ntohl(((const struct sockaddr_in *)a)->sin_addr.s_addr));
    if (a->sa_family == AF_INET6) return IN6_IS_ADDR_MULTICAST(&((const struct sockaddr_in6 *)a)->sin6_addr);
    return 0;
}

static uint32_t sock_join(int fd, const struct sockaddr *a) {
    int r;
    if (a->sa_family == AF_INET) {
        struct ip_mreq m;
        memset(&m, 0, sizeof m);
        m.imr_multiaddr = ((const struct sockaddr_in *)a)->sin_addr;
        r = setsockopt(fd, IPPROTO_IP, IP_ADD_MEMBERSHIP, &m, sizeof m);
    } else {
        struct ipv6_mreq m;
        memset(&m, 0, sizeof m);
        m.ipv6mr_multiaddr = ((const struct sockaddr_in6 *)a)->sin6_addr;
        r = setsockopt(fd, IPPROTO_IPV6, IPV6_JOIN_GROUP, &m, sizeof m);
    }
    return r ? sock_error() : SOCK_OK;
}

// Makes one attempt with one address. On success *out is the connected or bound socket.
static uint32_t sock_try(const struct addrinfo *a, uint64_t flags, uint64_t ttl, uint64_t timeout_ms, int *out) {
    int fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
    if (fd < 0) return sock_error();
    int one = 1;
    uint32_t code = SOCK_OK;
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
#ifdef SO_NOSIGPIPE
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
    if (flags & (OPEN_LISTEN | OPEN_RECEIVE)) {
        int multicast = (flags & OPEN_RECEIVE) && sock_is_multicast(a->ai_addr);
        if ((flags & OPEN_LISTEN) || multicast) setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        if (flags & OPEN_RECEIVE) {
            int room = 4 << 20;
            setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &room, sizeof room);
        }
        if (bind(fd, a->ai_addr, a->ai_addrlen)) code = sock_error();
        if (!code && multicast) code = sock_join(fd, a->ai_addr);
        if (!code && (flags & OPEN_LISTEN)) {
            if (listen(fd, 1)) code = sock_error();
            if (!code) code = sock_wait(fd, POLLIN, timeout_ms);
            if (!code) {
                int peer = accept(fd, NULL, NULL);
                if (peer < 0) code = sock_error();
                else {
                    close(fd);
                    fd = peer;
                    fcntl(fd, F_SETFD, FD_CLOEXEC);
                    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL, 0) | O_NONBLOCK);
                }
            }
        }
    } else {
        if (ttl && a->ai_family == AF_INET) {
            unsigned char hops = (unsigned char)ttl;
            int all = (int)ttl;
            setsockopt(fd, IPPROTO_IP, IP_MULTICAST_TTL, &hops, sizeof hops);
            setsockopt(fd, IPPROTO_IP, IP_TTL, &all, sizeof all);
        }
        if (connect(fd, a->ai_addr, a->ai_addrlen)) {
            if (errno != EINPROGRESS) code = sock_error();
            else {
                code = sock_wait(fd, POLLOUT, timeout_ms);
                int problem = 0;
                socklen_t size = sizeof problem;
                if (!code && (getsockopt(fd, SOL_SOCKET, SO_ERROR, &problem, &size) || problem)) {
                    if (problem) errno = problem;
                    code = sock_error();
                }
            }
        }
    }
    if (!code && (flags & OPEN_TCP)) setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    if (code) { close(fd); return code; }
    *out = fd;
    return SOCK_OK;
}

// An empty host means every address of this machine.
uint32_t bmpeg_sock_open(const uint8_t *host, size_t host_length, uint64_t port, uint64_t flags, uint64_t ttl,
                         uint64_t timeout_ms, uint64_t *handle) {
    char name[256], service[8];
    *handle = 0;
    if (host_length >= sizeof name || port > 65535) return SOCK_NAME;
    memcpy(name, host, host_length);
    name[host_length] = 0;
    snprintf(service, sizeof service, "%u", (unsigned)port);
    struct addrinfo hints, *list = NULL;
    memset(&hints, 0, sizeof hints);
    hints.ai_family = host_length ? AF_UNSPEC : AF_INET;
    hints.ai_socktype = flags & OPEN_TCP ? SOCK_STREAM : SOCK_DGRAM;
    hints.ai_flags = AI_NUMERICSERV | (host_length ? 0 : AI_PASSIVE);
    if (getaddrinfo(host_length ? name : NULL, service, &hints, &list)) return SOCK_NAME;
    uint32_t code = SOCK_NAME;
    for (const struct addrinfo *a = list; a; a = a->ai_next) {
        int fd = -1;
        code = sock_try(a, flags, ttl, timeout_ms, &fd);
        if (!code) { *handle = (uint64_t)fd; break; }
        if (code == SOCK_TIMEOUT) break;
    }
    freeaddrinfo(list);
    return code;
}

// Bind adjacent datagram sockets on the same interface as the control
// connection. Keep the first port reserved while trying its neighbour.
static in_port_t *sock_port(struct sockaddr_storage *a) {
    if (a->ss_family == AF_INET) return &((struct sockaddr_in *)a)->sin_port;
    return &((struct sockaddr_in6 *)a)->sin6_port;
}

uint32_t bmpeg_sock_pair(uint64_t control, uint64_t *even, uint64_t *odd, uint64_t *port) {
    struct sockaddr_storage local;
    socklen_t size = sizeof local;
    if (getsockname((int)control, (struct sockaddr *)&local, &size)) return sock_error();
    if (local.ss_family != AF_INET && local.ss_family != AF_INET6) return SOCK_UNSUPPORTED;
    struct addrinfo a = {0};
    a.ai_family = local.ss_family;
    a.ai_socktype = SOCK_DGRAM;
    a.ai_addr = (struct sockaddr *)&local;
    a.ai_addrlen = size;
    for (int i = 0; i < 32; ++i) {
        int first, other;
        *sock_port(&local) = 0;
        uint32_t code = sock_try(&a, OPEN_RECEIVE, 0, 0, &first);
        if (code) return code;
        if (getsockname(first, a.ai_addr, &size)) {
            code = sock_error();
            close(first);
            return code;
        }
        unsigned n = ntohs(*sock_port(&local));
        *sock_port(&local) = htons(n ^ 1);
        code = sock_try(&a, OPEN_RECEIVE, 0, 0, &other);
        if (!code) {
            *even = n & 1 ? other : first;
            *odd = n & 1 ? first : other;
            *port = n & ~1u;
            return SOCK_OK;
        }
        close(first);
        if (code != SOCK_ERRNO + EADDRINUSE) return code;
    }
    return SOCK_ERRNO + EADDRINUSE;
}

// The control peer supplies port numbers only. Never resolve a second host.
uint32_t bmpeg_sock_peer(uint64_t control, uint64_t handle, uint64_t port) {
    struct sockaddr_storage remote;
    socklen_t size = sizeof remote;
    if (getpeername((int)control, (struct sockaddr *)&remote, &size)) return sock_error();
    if (remote.ss_family != AF_INET && remote.ss_family != AF_INET6) return SOCK_UNSUPPORTED;
    *sock_port(&remote) = htons((uint16_t)port);
    if (connect((int)handle, (struct sockaddr *)&remote, size)) return sock_error();
    return SOCK_OK;
}

// Reads what is there, at most `length` bytes, or one datagram.
uint32_t bmpeg_sock_read(uint64_t handle, uint8_t *data, size_t length, uint64_t timeout_ms, uint64_t *got) {
    int fd = (int)handle;
    *got = 0;
    for (;;) {
        uint32_t code = sock_wait(fd, POLLIN, timeout_ms);
        if (code) return code;
        ssize_t n = recv(fd, data, length, 0);
        if (n > 0) { *got = (uint64_t)n; return SOCK_OK; }
        if (n == 0) {
            int kind = 0;
            socklen_t size = sizeof kind;
            // A datagram may be empty.
            if (!getsockopt(fd, SOL_SOCKET, SO_TYPE, &kind, &size) && kind == SOCK_DGRAM) return SOCK_OK;
            return SOCK_END;
        }
        if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) return sock_error();
    }
}

static int sock_is_datagram(int fd) {
    int type = 0;
    socklen_t size = sizeof type;
    return getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &size) == 0 && type == SOCK_DGRAM;
}

// Sends everything: one datagram, or bytes of a connection. A datagram that nobody listens for is
// lost like any other: the refusal that the system reports for an earlier one is not an error.
uint32_t bmpeg_sock_write(uint64_t handle, const uint8_t *data, size_t length, uint64_t timeout_ms) {
    int fd = (int)handle;
    size_t at = 0;
    while (at < length) {
        uint32_t code = sock_wait(fd, POLLOUT, timeout_ms);
        if (code) return code;
        ssize_t n = send(fd, data + at, length - at, MSG_NOSIGNAL);
        if (n >= 0) { at += (size_t)n; continue; }
        if (errno == ECONNREFUSED && sock_is_datagram(fd)) continue;
        if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK && errno != ENOBUFS) return sock_error();
    }
    return SOCK_OK;
}

// Tells the other side that nothing follows, and gives it time to read the rest.
void bmpeg_sock_close(uint64_t handle) {
    int fd = (int)handle;
    shutdown(fd, SHUT_WR);
    close(fd);
}

uint64_t bmpeg_sock_clock(void) { return (uint64_t)sock_now(); }

void bmpeg_sock_pause(uint64_t ms) {
    struct timespec left = { (time_t)(ms / 1000), (long)(ms % 1000) * 1000000 };
    while (nanosleep(&left, &left) && errno == EINTR) {}
}

void bmpeg_sock_reason(uint32_t code, uint8_t *message, size_t length, uint64_t *said) {
    const char *text = strerror((int)(code - SOCK_ERRNO));
    size_t n = strlen(text);
    if (n > length) n = length;
    memcpy(message, text, n);
    *said = n;
}

#else

uint32_t bmpeg_sock_open(const uint8_t *host, size_t host_length, uint64_t port, uint64_t flags, uint64_t ttl,
                         uint64_t timeout_ms, uint64_t *handle) {
    (void)host; (void)host_length; (void)port; (void)flags; (void)ttl; (void)timeout_ms;
    *handle = 0;
    return SOCK_UNSUPPORTED;
}
uint32_t bmpeg_sock_pair(uint64_t control, uint64_t *even, uint64_t *odd, uint64_t *port) {
    (void)control; (void)even; (void)odd; (void)port;
    return SOCK_UNSUPPORTED;
}
uint32_t bmpeg_sock_peer(uint64_t control, uint64_t handle, uint64_t port) {
    (void)control; (void)handle; (void)port;
    return SOCK_UNSUPPORTED;
}
uint32_t bmpeg_sock_read(uint64_t handle, uint8_t *data, size_t length, uint64_t timeout_ms, uint64_t *got) {
    (void)handle; (void)data; (void)length; (void)timeout_ms;
    *got = 0;
    return SOCK_UNSUPPORTED;
}
uint32_t bmpeg_sock_write(uint64_t handle, const uint8_t *data, size_t length, uint64_t timeout_ms) {
    (void)handle; (void)data; (void)length; (void)timeout_ms;
    return SOCK_UNSUPPORTED;
}
void bmpeg_sock_close(uint64_t handle) { (void)handle; }
uint64_t bmpeg_sock_clock(void) { return 0; }
void bmpeg_sock_pause(uint64_t ms) { (void)ms; }
void bmpeg_sock_reason(uint32_t code, uint8_t *message, size_t length, uint64_t *said) {
    (void)code; (void)message; (void)length;
    *said = 0;
}

#endif
