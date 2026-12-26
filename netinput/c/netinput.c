// One bounded HTTP(S) GET through the system's libcurl. The library is opened by absolute path on the
// first request, so the program neither links to it nor needs it for local files.
#include <stddef.h>
#include <stdint.h>
#if defined(__APPLE__) || defined(__linux__)
#include <errno.h>
#include <time.h>

void bmpeg_net_pause(uint64_t ms) {
    struct timespec remaining = { (time_t)(ms / 1000), (long)(ms % 1000) * 1000000 };
    while (nanosleep(&remaining, &remaining) && errno == EINTR) {}
}
#else
void bmpeg_net_pause(uint64_t ms) { (void)ms; }
#endif

// Result codes shared with src/netinput.blood.
enum {
    NET_OK = 0,
    NET_UNSUPPORTED = 1,
    NET_MEMORY = 2,
    NET_SETUP = 3,
    NET_TRANSFER = 4,
    NET_TOO_LARGE = 5,
    NET_STATUS = 6,
};

typedef struct {
    uint8_t *data;
    size_t length;
    size_t capacity;
    size_t limit;
    uint32_t problem;
} Body;

#if defined(__APPLE__) || defined(__linux__)

#include <dlfcn.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// The parts of libcurl's stable ABI that are used here, so that its headers are not needed.
enum {
    OPT_WRITEDATA = 10001,
    OPT_URL = 10002,
    OPT_PROXY = 10004,
    OPT_RANGE = 10007,
    OPT_ERRORBUFFER = 10010,
    OPT_USERAGENT = 10018,
    OPT_WRITEFUNCTION = 20011,
    OPT_LOW_SPEED_LIMIT = 19,
    OPT_LOW_SPEED_TIME = 20,
    OPT_SSLVERSION = 32,
    OPT_NETRC = 51,
    OPT_FOLLOWLOCATION = 52,
    OPT_SSL_VERIFYPEER = 64,
    OPT_HTTPGET = 80,
    OPT_SSL_VERIFYHOST = 81,
    OPT_NOSIGNAL = 99,
    OPT_MAXFILESIZE_LARGE = 30117,
    OPT_TIMEOUT_MS = 155,
    OPT_CONNECTTIMEOUT_MS = 156,
    OPT_PROTOCOLS = 181,
    INFO_RESPONSE_CODE = 0x200002,
    INFO_REDIRECT_URL = 0x10001F,
    CODE_FILESIZE_EXCEEDED = 63,
    ERROR_SIZE = 256,
};
#define GLOBAL_DEFAULT 3L
#define PROTOCOLS_HTTP_HTTPS 3L
#define TLS_1_2_OR_LATER 6L

typedef void Curl;
typedef size_t (*Write)(char *, size_t, size_t, void *);

static struct {
    int (*global_init)(long);
    Curl *(*easy_init)(void);
    int (*setopt)(Curl *, int, ...);
    int (*perform)(Curl *);
    int (*getinfo)(Curl *, int, ...);
    void (*cleanup)(Curl *);
    const char *(*strerror)(int);
    int ready;
} lib;
static pthread_once_t lib_once = PTHREAD_ONCE_INIT;

static void net_load(void) {
    static const char *const paths[] = {
#if defined(__APPLE__)
        "/usr/lib/libcurl.4.dylib",
#else
#if defined(__x86_64__)
        "/usr/lib/x86_64-linux-gnu/libcurl.so.4",
#elif defined(__aarch64__)
        "/usr/lib/aarch64-linux-gnu/libcurl.so.4",
#endif
        "/usr/lib64/libcurl.so.4",
        "/usr/lib/libcurl.so.4",
#endif
    };
    void *handle = NULL;
    for (size_t i = 0; !handle && i < sizeof paths / sizeof *paths; i++) {
        handle = dlopen(paths[i], RTLD_NOW | RTLD_LOCAL);
    }
    if (!handle) return;
    *(void **)&lib.global_init = dlsym(handle, "curl_global_init");
    *(void **)&lib.easy_init = dlsym(handle, "curl_easy_init");
    *(void **)&lib.setopt = dlsym(handle, "curl_easy_setopt");
    *(void **)&lib.perform = dlsym(handle, "curl_easy_perform");
    *(void **)&lib.getinfo = dlsym(handle, "curl_easy_getinfo");
    *(void **)&lib.cleanup = dlsym(handle, "curl_easy_cleanup");
    *(void **)&lib.strerror = dlsym(handle, "curl_easy_strerror");
    // The library stays loaded for the life of the process.
    lib.ready = lib.global_init && lib.easy_init && lib.setopt && lib.perform && lib.getinfo &&
                lib.cleanup && lib.strerror && lib.global_init(GLOBAL_DEFAULT) == 0;
}

// Refuses the first byte over the limit, whatever length the server announced.
static size_t net_write(char *data, size_t size, size_t count, void *context) {
    Body *body = context;
    if (size && count > SIZE_MAX / size) { body->problem = NET_TOO_LARGE; return 0; }
    size_t n = size * count;
    if (n > body->limit - body->length) { body->problem = NET_TOO_LARGE; return 0; }
    if (n > body->capacity - body->length) {
        size_t capacity = body->capacity ? body->capacity : 65536;
        while (capacity < body->length + n) capacity *= 2;
        if (capacity > body->limit) capacity = body->limit;
        uint8_t *grown = realloc(body->data, capacity);
        if (!grown) { body->problem = NET_MEMORY; return 0; }
        body->data = grown;
        body->capacity = capacity;
    }
    if (n) memcpy(body->data + body->length, data, n);
    body->length += n;
    return n;
}

static int net_configure(Curl *curl, const char *url, Body *body, char *error, uint64_t timeout_ms,
                         const char *range) {
    int bad = 0;
    if (range) bad |= lib.setopt(curl, OPT_RANGE, range);
    long total = (long)timeout_ms;
    bad |= lib.setopt(curl, OPT_ERRORBUFFER, error);
    bad |= lib.setopt(curl, OPT_URL, url);
    bad |= lib.setopt(curl, OPT_PROTOCOLS, PROTOCOLS_HTTP_HTTPS);
    bad |= lib.setopt(curl, OPT_FOLLOWLOCATION, 0L);
    bad |= lib.setopt(curl, OPT_HTTPGET, 1L);
    // An empty proxy also overrides http_proxy and the like, which may hold a password.
    bad |= lib.setopt(curl, OPT_PROXY, "");
    bad |= lib.setopt(curl, OPT_NETRC, 0L);
    bad |= lib.setopt(curl, OPT_USERAGENT, "bmpeg");
    bad |= lib.setopt(curl, OPT_SSL_VERIFYPEER, 1L);
    bad |= lib.setopt(curl, OPT_SSL_VERIFYHOST, 2L);
    bad |= lib.setopt(curl, OPT_SSLVERSION, TLS_1_2_OR_LATER);
    bad |= lib.setopt(curl, OPT_NOSIGNAL, 1L);
    bad |= lib.setopt(curl, OPT_TIMEOUT_MS, total);
    bad |= lib.setopt(curl, OPT_CONNECTTIMEOUT_MS, total < 15000 ? total : 15000L);
    bad |= lib.setopt(curl, OPT_LOW_SPEED_LIMIT, 1L);
    bad |= lib.setopt(curl, OPT_LOW_SPEED_TIME, 30L);
    bad |= lib.setopt(curl, OPT_MAXFILESIZE_LARGE, (int64_t)body->limit);
    bad |= lib.setopt(curl, OPT_WRITEFUNCTION, (Write)net_write);
    bad |= lib.setopt(curl, OPT_WRITEDATA, body);
    return bad;
}

static void net_say(const char *text, uint8_t *out, size_t out_length, uint64_t *said) {
    size_t n = strlen(text);
    if (n > out_length) n = out_length;
    memcpy(out, text, n);
    *said = n;
}

// On success `handle` holds the body until bmpeg_net_close. On failure it stays 0.
//
// A `range_length` above 0 asks for that many bytes from `range_from`, and a 206 answer is accepted.
// A redirect answer puts the Location, made absolute by libcurl, in `message`.
uint32_t bmpeg_net_get(const uint8_t *url, size_t url_length, uint64_t limit, uint64_t timeout_ms,
                       uint64_t range_from, uint64_t range_length,
                       uint64_t *handle, uint64_t *length, uint64_t *status, uint8_t *message,
                       size_t message_length, uint64_t *said) {
    *handle = 0; *length = 0; *status = 0; *said = 0;
    pthread_once(&lib_once, net_load);
    if (!lib.ready) return NET_UNSUPPORTED;

    char error[ERROR_SIZE] = {0};
    char range[48] = {0};
    if (range_length) {
        if (range_from > INT64_MAX / 2 || range_length > INT64_MAX / 2) return NET_SETUP;
        snprintf(range, sizeof range, "%llu-%llu", (unsigned long long)range_from,
                 (unsigned long long)(range_from + range_length - 1));
    }
    uint32_t result = NET_MEMORY;
    Curl *curl = NULL;
    char *text = malloc(url_length + 1);
    Body *body = calloc(1, sizeof *body);
    if (!text || !body) goto done;
    memcpy(text, url, url_length);
    text[url_length] = 0;
    body->limit = limit;
    curl = lib.easy_init();
    if (!curl) goto done;
    if (net_configure(curl, text, body, error, timeout_ms, range_length ? range : NULL)) { result = NET_SETUP; goto done; }

    int code = lib.perform(curl);
    long answer = 0;
    lib.getinfo(curl, INFO_RESPONSE_CODE, &answer);
    *status = answer > 0 ? (uint64_t)answer : 0;
    // The status comes first: the size of an error page or a redirect does not matter.
    int good = answer == 200 || (range_length && answer == 206);
    if (answer >= 300 || (code == 0 && !good)) {
        result = NET_STATUS;
        char *place = NULL;
        if (answer >= 300 && answer < 400 && lib.getinfo(curl, INFO_REDIRECT_URL, &place) == 0 && place && strlen(place) <= message_length) {
            net_say(place, message, message_length, said);
        }
    }
    else if (body->problem) result = body->problem;
    else if (code == CODE_FILESIZE_EXCEEDED) result = NET_TOO_LARGE;
    else if (code) {
        result = NET_TRANSFER;
        net_say(error[0] ? error : lib.strerror(code), message, message_length, said);
    } else {
        result = NET_OK;
        *length = body->length;
        *handle = (uint64_t)(uintptr_t)body;
        body = NULL;
    }
done:
    if (curl) lib.cleanup(curl);
    if (body) free(body->data);
    free(body);
    free(text);
    return result;
}

void bmpeg_net_copy(uint64_t handle, uint8_t *out, size_t out_length) {
    const Body *body = (const Body *)(uintptr_t)handle;
    size_t n = body->length < out_length ? body->length : out_length;
    if (n) memcpy(out, body->data, n);
}

void bmpeg_net_close(uint64_t handle) {
    Body *body = (Body *)(uintptr_t)handle;
    free(body->data);
    free(body);
}

#else

uint32_t bmpeg_net_get(const uint8_t *url, size_t url_length, uint64_t limit, uint64_t timeout_ms,
                       uint64_t range_from, uint64_t range_length,
                       uint64_t *handle, uint64_t *length, uint64_t *status, uint8_t *message,
                       size_t message_length, uint64_t *said) {
    (void)range_from; (void)range_length; (void)url; (void)url_length; (void)limit; (void)timeout_ms; (void)message; (void)message_length;
    *handle = 0; *length = 0; *status = 0; *said = 0;
    return NET_UNSUPPORTED;
}
void bmpeg_net_copy(uint64_t handle, uint8_t *out, size_t out_length) {
    (void)handle; (void)out; (void)out_length;
}
void bmpeg_net_close(uint64_t handle) { (void)handle; }

#endif
