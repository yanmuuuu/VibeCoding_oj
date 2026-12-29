"""Read the assistant SSE stream from stdin. Never echo the conversation."""
import json
import sys
import time


def measure(lines, clock=time.monotonic):
    start = clock()
    times = []
    event = ""
    for raw in lines:
        key, _, value = raw.decode("utf-8").strip().partition(":")
        if key == "event":
            event = value.strip()
        if key != "data":
            continue
        data = json.loads(value)
        elapsed = clock() - start
        if event == "error":
            raise ValueError("助手返回错误事件")
        if event == "delta" and data.get("text", "").strip():
            times.append(elapsed)
        if event == "done":
            if not times:
                raise ValueError("回答结束前未收到正文")
            return len(times), times[0], times[-1], elapsed
    raise ValueError("流已断开，缺少 done 事件")


if __name__ == "__main__":
    try:
        n, first, last, end = measure(sys.stdin.buffer)
    except ValueError as exc:
        raise SystemExit(str(exc))
    print(f"有效增量 {n}，首段 {first:.2f}s，末段 {last:.2f}s，结束 {end:.2f}s")
