#!/usr/bin/env python3
"""Calculate development time from proxy log files.

Parses SESSION_REQUEST / SESSION_COMPLETE markers to compute:
- Total elapsed time (first request to last completion)
- Net dev time (sum of processing times)
- User wait time (gaps between sessions)
- Request count
"""
import re
import sys
from datetime import datetime


SESSION_REQUEST_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*SESSION_REQUEST model=(\S+) timestamp=(\S+)"
)
SESSION_COMPLETE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*SESSION_COMPLETE elapsed=([\d.]+)s timestamp=(\S+)"
)
LOG_TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"


def parse_log(path: str):
    requests = []
    completes = []

    with open(path) as f:
        for line in f:
            m = SESSION_REQUEST_RE.search(line)
            if m:
                ts = datetime.strptime(m.group(1), LOG_TIMESTAMP_FMT)
                requests.append({"log_ts": ts, "model": m.group(2), "iso_ts": m.group(3)})
                continue
            m = SESSION_COMPLETE_RE.search(line)
            if m:
                ts = datetime.strptime(m.group(1), LOG_TIMESTAMP_FMT)
                completes.append({"log_ts": ts, "elapsed": float(m.group(2)), "iso_ts": m.group(3)})

    return requests, completes


def calc_times(requests, completes):
    # Pair requests with completes (1:1 order)
    pairs = list(zip(requests, completes))
    if not pairs:
        return None

    total_processing = sum(c["elapsed"] for _, c in pairs)

    first_ts = pairs[0][0]["log_ts"]
    last_ts = pairs[-1][1]["log_ts"]
    total_elapsed = (last_ts - first_ts).total_seconds()

    # User wait = gap between SESSION_COMPLETE[i] and SESSION_REQUEST[i+1]
    user_wait = 0.0
    for i in range(len(pairs) - 1):
        complete_ts = pairs[i][1]["log_ts"]
        next_request_ts = pairs[i + 1][0]["log_ts"]
        gap = (next_request_ts - complete_ts).total_seconds()
        if gap > 0:
            user_wait += gap

    return {
        "total_elapsed": total_elapsed,
        "net_dev_time": total_processing,
        "user_wait_time": user_wait,
        "request_count": len(pairs),
        "first": first_ts,
        "last": last_ts,
    }


def fmt_duration(seconds: float) -> str:
    h = int(seconds) // 3600
    m = (int(seconds) % 3600) // 60
    s = int(seconds) % 60
    parts = []
    if h:
        parts.append(f"{h}h")
    if m or h:
        parts.append(f"{m}m")
    parts.append(f"{s}s")
    return " ".join(parts)


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <log_file> [log_file2 ...]")
        sys.exit(1)

    all_requests = []
    all_completes = []
    for path in sys.argv[1:]:
        requests, completes = parse_log(path)
        all_requests.extend(requests)
        all_completes.extend(completes)

    # Sort by timestamp
    all_requests.sort(key=lambda x: x["log_ts"])
    all_completes.sort(key=lambda x: x["log_ts"])

    result = calc_times(all_requests, all_completes)
    if result is None:
        print("No SESSION_REQUEST/SESSION_COMPLETE pairs found.")
        sys.exit(0)

    print(f"Period:         {result['first']} ~ {result['last']}")
    print(f"Total elapsed:  {fmt_duration(result['total_elapsed'])} ({result['total_elapsed']:.1f}s)")
    print(f"Net dev time:   {fmt_duration(result['net_dev_time'])} ({result['net_dev_time']:.1f}s)")
    print(f"User wait time: {fmt_duration(result['user_wait_time'])} ({result['user_wait_time']:.1f}s)")
    print(f"Requests:       {result['request_count']}")


if __name__ == "__main__":
    main()
