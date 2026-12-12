"""A local release server that serves a download the way a degraded WAN path did (shared helper).

The first `stall` archive connections (in order) trickle at ~640 B/s, far under any speed floor; a
NEW connection is fast, and a `Range: bytes=N-` request is served from byte N. The prefetch must-fire
tests (uv, node, npm) run the SHIPPED scripts against it to prove a stalled flow is cut at the floor
and the retry is a new connection.
"""
from __future__ import annotations

import hashlib
import io
import os
import tarfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def tarball(prefix: str, members: tuple[tuple[str, bytes], ...]) -> bytes:
    """A .tar.gz of `members` under `prefix/`, plus a random `pad` so a trickle cannot finish in a window."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for member, data in (*members, ("pad", os.urandom(256 * 1024))):
            info = tarfile.TarInfo(f"{prefix}/{member}")
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class TrickleServer:
    """`is_archive(path)` names the archive; `small(server, path)` answers any other path (None = 404)."""

    def __init__(self, body: bytes, stall: int, sha: str | None,
                 is_archive: Callable[[str], bool],
                 small: Callable[[TrickleServer, str], bytes | None]) -> None:
        self.body = body
        self.sha = sha or hashlib.sha256(body).hexdigest()
        self.stall, self.archive_hits, self.requests = stall, 0, 0
        self.resumed_at = 0   # the highest offset a Range request asked to resume from
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802
                outer.requests += 1
                if not is_archive(self.path):
                    payload = small(outer, self.path)
                    if payload is None:
                        self.send_error(404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                outer.archive_hits += 1
                first = int((self.headers.get("Range") or "bytes=0-").removeprefix("bytes=").split("-")[0])
                outer.resumed_at = max(outer.resumed_at, first)
                body = outer.body[first:]
                self.send_response(206 if first else 200)
                if first:
                    self.send_header("Content-Range", f"bytes {first}-{len(outer.body) - 1}/{len(outer.body)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if outer.archive_hits <= outer.stall:
                        for i in range(0, len(body), 64):  # ~640 B/s: far under any floor
                            self.wfile.write(body[i:i + 64])
                            self.wfile.flush()
                            time.sleep(0.1)
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
