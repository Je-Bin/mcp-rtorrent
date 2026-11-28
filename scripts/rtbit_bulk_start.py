#!/usr/bin/env python3
"""Resume paused torrents in bulk through the rtbit HTTP API (v7).

The API key is read from the RTBIT_API_KEY environment variable, never from the
command line. Finished torrents and downloaded files are left untouched.

Usage:
  RTBIT_URL=http://rtbit.local:3030 RTBIT_API_KEY=rtb_... \\
      python scripts/rtbit_bulk_start.py [--all] [--id 42] [--dry-run]
"""
import argparse
import json
import os
import urllib.parse
import urllib.request


def request(base, key, path, method="GET", query=None):
    url = base + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
    req = urllib.request.Request(url, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body


def torrents(base, key):
    payload = request(base, key, "/torrents", query={"with_stats": "true"})
    if isinstance(payload, dict):
        for name in ("torrents", "data", "items"):
            if isinstance(payload.get(name), list):
                return payload[name]
    return payload if isinstance(payload, list) else []


def main():
    ap = argparse.ArgumentParser(description="Resume paused torrents in rtbit")
    ap.add_argument("--all", action="store_true", help="resume every paused torrent")
    ap.add_argument("--id", action="append", default=[], help="resume one specific id")
    ap.add_argument("--dry-run", action="store_true", help="only show what would be done")
    args = ap.parse_args()

    base = os.environ.get("RTBIT_URL", "").rstrip("/")
    key = os.environ.get("RTBIT_API_KEY", "")
    if not base:
        ap.error("RTBIT_URL is not set (e.g. RTBIT_URL=http://rtbit.local:3030)")
    if not key:
        ap.error("RTBIT_API_KEY is not set")

    targets = []
    if args.id:
        targets = [str(i) for i in args.id]
    elif args.all:
        for t in torrents(base, key):
            stats = t.get("stats") or {}
            if stats.get("state") == "paused" and not stats.get("finished"):
                targets.append(str(t.get("id")))

    print("targets: %d" % len(targets))
    ok = ko = 0
    for tid in targets:
        if args.dry_run:
            print("  [dry-run] start %s" % tid)
            continue
        try:
            request(base, key, "/torrents/%s/start" % urllib.parse.quote(tid), method="POST")
            ok += 1
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed silently
            ko += 1
            print("  FAILED %s: %s" % (tid, exc))
    print("resumed: %d | failed: %d" % (ok, ko))


if __name__ == "__main__":
    main()
