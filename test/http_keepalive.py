"""Exercise the C++ listener directly, without Nginx or a logged-in account."""
import sys
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from threading import Barrier
from time import monotonic

port = int(sys.argv[1]) if len(sys.argv) == 2 else 8081
start = Barrier(12)


def browse(_):
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    elapsed = []
    try:
        start.wait(timeout=10)
        for _ in range(6):
            then = monotonic()
            conn.request("GET", "/api/announcements", headers={"Connection": "keep-alive"})
            response = conn.getresponse()
            response.read()
            assert response.status == 200 and response.will_close
            elapsed.append(monotonic() - then)
    finally:
        conn.close()
    return elapsed


with ThreadPoolExecutor(max_workers=12) as workers:
    times = sorted(t for batch in workers.map(browse, range(12)) for t in batch)
print(f"{len(times)} requests, p95 {times[68]:.3f}s, max {times[-1]:.3f}s")
