#!/usr/bin/env python3
"""Runs the Blood tests, then fetches from servers on 127.0.0.1. Nothing leaves the machine."""
import concurrent.futures
import hashlib
import http.server
import os
import pathlib
import shutil
import ssl
import subprocess
import tempfile
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent.parent
BLOOD = os.environ.get("BLOOD", str(HERE.parent / ".tools/blood"))
CAP = 256 << 20
SMALL = bytes(range(256)) * 1000
CHUNK = bytes(1 << 20)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def head(self, status, *headers):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def chunks(self, total):
        self.head(200, ("Transfer-Encoding", "chunked"))
        while total:
            n = min(total, len(CHUNK))
            self.wfile.write(b"%x\r\n" % n + CHUNK[:n] + b"\r\n")
            total -= n
        self.wfile.write(b"0\r\n\r\n")

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        try:
            self.answer()
        except OSError:
            self.close_connection = True

    def answer(self):
        path = self.path.split("?")[0]
        if path == "/small":
            self.head(200, ("Content-Length", str(len(SMALL))))
            self.wfile.write(SMALL)
        elif path == "/empty":
            self.head(200, ("Content-Length", "0"))
        elif path == "/cap":
            self.chunks(CAP)
        elif path == "/over":
            self.chunks(CAP + 1)
        elif path == "/announced":
            self.head(200, ("Content-Length", str(CAP + 1)))
        elif path == "/chunked-small":
            self.chunks(1001)
        elif path == "/short":
            self.head(200, ("Content-Length", "1000"))
            self.wfile.write(b"x" * 10)
        elif path == "/stall":
            self.head(200, ("Content-Length", "1000"))
            self.wfile.write(b"x" * 10)
            self.wfile.flush()
            time.sleep(4)
        elif path == "/silent":
            time.sleep(4)
        elif path == "/to-file":
            self.head(302, ("Location", "file:///etc/hosts"), ("Content-Length", "0"))
        elif path == "/to-small":
            self.head(301, ("Location", "/small"), ("Content-Length", "0"))
        elif path == "/ranged":
            first, last = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
            part = SMALL[first:last + 1]
            self.head(206, ("Content-Range", "bytes %d-%d/%d" % (first, last, len(SMALL))),
                      ("Content-Length", str(len(part))))
            self.wfile.write(part)
        elif path.startswith("/hop/"):
            left = int(path[5:])
            self.head(302, ("Location", "/hop/%d" % (left - 1) if left else "/small"), ("Content-Length", "0"))
        elif path == "/to-ranged":
            self.head(302, ("Location", "/ranged"), ("Content-Length", "0"))
        elif path == "/loop":
            self.head(302, ("Location", "/loop"), ("Content-Length", "0"))
        elif path == "/away":
            self.head(302, ("Location", "http://localhost:%d/small" % self.server.server_address[1]),
                      ("Content-Length", "0"))
        elif path == "/nowhere":
            self.head(302, ("Content-Length", "0"))
        elif path == "/401":
            self.head(401, ("WWW-Authenticate", 'Basic realm="x"'), ("Content-Length", "0"))
        elif path == "/204":
            self.head(204)
        else:
            self.head(404, ("Content-Length", "4"))
            self.wfile.write(b"gone")


def serve(context=None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.seen = []
    server.handle_error = lambda *args: None
    if context:
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "127.0.0.1:%d" % server.server_address[1], server.seen


def run(*args, **options):
    return subprocess.run([str(a) for a in args], check=True, **options)


def build(work, name, authority=None):
    """The driver is an application, so it gets a workspace of its own beside a copy of the module."""
    space = work / name
    shutil.copytree(HERE, space / "netinput", ignore=shutil.ignore_patterns("tests"))
    if authority:
        # The module has no way to trust another authority, so this copy of its C code gets one: CURLOPT_CAINFO.
        source = space / "netinput/c/netinput.c"
        text, anchor = source.read_text(), "    bad |= lib.setopt(curl, OPT_NOSIGNAL, 1L);\n"
        assert text.count(anchor) == 1
        source.write_text(text.replace(anchor, anchor + '    bad |= lib.setopt(curl, 10065, "%s");\n' % authority))
    (space / "fetch").mkdir()
    shutil.copy(HERE / "tests/fetch.blood.in", space / "fetch/fetch.blood")
    (space / "workspace.blood").write_text('Workspace { toolchain: "0.0.21", members: ["netinput", "fetch"] }\n')
    (space / "fetch/package.blood").write_text(
        'Package { name: "fetch", entry: "fetch.main", deps: [Dep { name: "netinput", allow_ffi: true }] }\n')
    if not authority:
        run(BLOOD, "check", cwd=space)
        run(BLOOD, "test", "netinput", cwd=space)
    run(BLOOD, "build", "fetch.main", "--release", "-o", work / (name + "-driver"), cwd=space)
    return work / (name + "-driver")


def certificates(work):
    def openssl(*args):
        run("openssl", *args, cwd=work, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
            "-subj", "/CN=bmpeg test CA", "-addext", "keyUsage=critical,keyCertSign")
    for name, san in (("good", "IP:127.0.0.1,DNS:localhost"), ("other", "DNS:other.invalid")):
        openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", name + ".key", "-out", name + ".csr",
                "-subj", "/CN=" + name)
        (work / "ext").write_text("subjectAltName=" + san + "\nextendedKeyUsage=serverAuth\n")
        openssl("x509", "-req", "-in", name + ".csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
                "-out", name + ".pem", "-days", "2", "-extfile", "ext")


def tls_server(work, name):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(work / (name + ".pem"), work / (name + ".key"))
    return serve(context)


def fetch(program, out, url, *limits, env=None):
    out.unlink(missing_ok=True)
    done = subprocess.run([str(program), url, str(out), *map(str, limits)], capture_output=True, text=True,
                          timeout=120, env={**os.environ, **(env or {})})
    return done.returncode, done.stderr.strip()


class Checks:
    def __init__(self, program):
        self.program, self.out = program, program.with_name(program.name + ".out")

    def gets(self, label, url, want, *limits, **options):
        code, said = fetch(self.program, self.out, url, *limits, **options)
        assert code == 0, (label, code, said)
        with self.out.open("rb") as f:
            assert hashlib.file_digest(f, "sha256").digest() == hashlib.sha256(want).digest(), label
        print("ok:", label, flush=True)

    def refuses(self, label, url, want, *limits, **options):
        code, said = fetch(self.program, self.out, url, *limits, **options)
        assert code == 2 and want in said and not self.out.exists(), (label, code, said)
        print("ok:", label, "is refused:", said, flush=True)


def check_http(work, driver):
    checks = Checks(driver)
    gets, refuses = checks.gets, checks.refuses
    host, seen = serve()
    base = "http://" + host
    gets("small body", base + "/small?q=1#part", SMALL)
    path, headers = seen[-1]
    assert path == "/small?q=1", path
    assert not {"Authorization", "Cookie", "Proxy-Authorization"} & set(headers), headers
    gets("uppercase scheme", base.replace("http", "HTTP") + "/small", SMALL)
    gets("empty body", base + "/empty", b"")
    gets("exactly 256 MiB, chunked", base + "/cap", bytes(CAP))
    refuses("256 MiB and a byte, chunked", base + "/over", "larger than 268435456 bytes")
    refuses("256 MiB and a byte, announced", base + "/announced", "larger than 268435456 bytes")
    gets("body at a smaller limit", base + "/chunked-small", bytes(1001), 1001, 5000)
    refuses("body over a smaller limit", base + "/chunked-small", "larger than 1000 bytes", 1000, 5000)
    refuses("truncated body", base + "/short", "the download failed")
    for path in ("/stall", "/silent"):
        start = time.monotonic()
        refuses(path, base + path, "the download failed", CAP, 700)
        assert time.monotonic() - start < 3, path
    seen.clear()
    refuses("redirect", base + "/to-small", "redirect (301)")
    refuses("redirect to a file", base + "/to-file", "redirect (302)")
    assert [p for p, _ in seen] == ["/to-small", "/to-file"], seen
    refuses("401", base + "/401", "status 401")
    refuses("404", base + "/404", "status 404")
    refuses("204", base + "/204", "status 204")

    seen.clear()
    refuses("credentials", "http://user:secret@" + host + "/small", "user name or password")
    for url in ("file:///etc/hosts", "ftp://" + host + "/x", "gopher://" + host + "/x"):
        refuses(url, url, "only http:// and https://")
    assert not seen, seen
    dead = {"http_proxy": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1", "all_proxy": "http://127.0.0.1:1"}
    gets("proxy variables ignored", base + "/small", SMALL, env=dead)
    home = work / "home"
    home.mkdir()
    (home / ".netrc").write_text("machine 127.0.0.1 login user password secret\n")
    (home / ".netrc").chmod(0o600)
    gets("netrc ignored", base + "/small", SMALL, env={"HOME": str(home)})
    assert "Authorization" not in seen[-1][1], seen[-1]
    refuses("closed port", "http://127.0.0.1:1/", "the download failed")


def check_parts(driver):
    """Byte ranges, and redirects that stay on the origin."""
    checks = Checks(driver)
    limits = (CAP, 5000)
    host, seen = serve()
    base = "http://" + host
    checks.gets("byte range", base + "/ranged", SMALL[300:1300], *limits, 300, 1000)
    assert seen[-1][1]["Range"] == "bytes=300-1299", seen[-1]
    checks.gets("byte range after a redirect", base + "/to-ranged", SMALL[300:1300], *limits, 300, 1000)
    assert "Range" in seen[-1][1], seen[-1]
    checks.gets("range that is the whole file", base + "/small", SMALL, *limits, 0, len(SMALL))
    # A server without ranges sends the file from its start, so the length alone proves nothing.
    checks.refuses("range that the server ignored", base + "/small", "did not send the byte range",
                   *limits, 1000, len(SMALL))
    checks.refuses("range past the end", base + "/ranged", "did not send the byte range",
                   *limits, len(SMALL) - 10, 20)
    checks.refuses("range over the limit", base + "/ranged", "byte range is too large", 10, 5000, 0, 11)

    code, said = fetch(driver, checks.out, base + "/hop/4", *limits, 0, 0)
    assert (code, said) == (0, base + "/small"), (code, said)
    checks.gets("five redirects", base + "/hop/4", SMALL, *limits, 0, 0)
    checks.refuses("six redirects", base + "/hop/5", "more than 5 redirects", *limits, 0, 0)
    seen.clear()
    checks.refuses("redirect loop", base + "/loop", "more than 5 redirects", *limits, 0, 0)
    assert len(seen) == 6, seen
    seen.clear()
    checks.refuses("redirect to another origin", base + "/away", "another origin", *limits, 0, 0)
    checks.refuses("redirect from a part to a file", base + "/to-file", "only http:// and https://", *limits, 0, 0)
    checks.refuses("redirect without a location", base + "/nowhere", "without a usable location", *limits, 0, 0)
    assert [p for p, _ in seen] == ["/away", "/to-file", "/nowhere"], seen


def check_tls(work, driver, trusting):
    (good, good_seen), (other, other_seen) = tls_server(work, "good"), tls_server(work, "other")
    trusted = Checks(trusting)
    Checks(driver).refuses("TLS from an unknown authority", "https://" + good + "/small", "certificate")
    trusted.refuses("TLS for another host", "https://" + other + "/small", "the download failed")
    assert not good_seen and not other_seen
    trusted.gets("TLS from a trusted authority", "https://" + good + "/small", SMALL)


def main(work):
    with concurrent.futures.ThreadPoolExecutor() as pool:
        ready = pool.submit(certificates, work)
        plain, trusting = pool.submit(build, work, "plain"), pool.submit(build, work, "trusting", work / "ca.pem")
        ready.result()
        # Both groups write to files of their own, and each server keeps its own list of requests.
        plain, trusting = plain.result(), trusting.result()
        tls_out = shutil.copy(plain, work / "plain-tls-driver")
        parts = shutil.copy(plain, work / "plain-parts-driver")
        for group in (pool.submit(check_http, work, plain), pool.submit(check_parts, parts),
                      pool.submit(check_tls, work, tls_out, trusting)):
            group.result()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="netinput.") as directory:
        main(pathlib.Path(directory).resolve())
