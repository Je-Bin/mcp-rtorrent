#!/usr/bin/env python3
"""MCP server for rtbit (rusttorrent) - a Rust BitTorrent client.

rtbit exposes an HTTP API (v7) with the routes /torrents, /stats, /torrents/{id},
... authenticated with a Bearer API key (``Authorization: Bearer rtb_...``).

Configuration through environment variables:

  RTBIT_URL      base URL of the rtbit API (default http://192.0.2.10:3030)
  RTBIT_API_KEY  rtbit API key (rtb_...)

Destructive tools (deleting a torrent) are deliberately not exposed: the agent
can add, pause and resume torrents, but never erase them.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer

BASE_URL = os.environ.get("RTBIT_URL", "http://192.0.2.10:3030").rstrip("/")
API_KEY = os.environ.get("RTBIT_API_KEY", "")

mcp = MCPServer(
    "rusttorrent",
    instructions=(
        "rtbit (rusttorrent) BitTorrent client: list torrents, their progress "
        "and their peers; pause/resume; add a magnet. Deleting a torrent is "
        "deliberately not exposed."
    ),
)


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #
def _config_error():
    """Return an actionable error when the server is not configured."""
    if not API_KEY:
        return {
            "_error": "RTBIT_API_KEY is not set",
            "_detail": "Export the rtbit API key before starting the server: "
                       "export RTBIT_API_KEY='rtb_...'",
        }
    return None


def _request(path, method="GET", query=None, body=None, content_type=None):
    url = BASE_URL + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    data = body.encode("utf-8") if isinstance(body, str) else body
    req = urllib.request.Request(url, data=data, method=method)
    if API_KEY:
        req.add_header("Authorization", "Bearer " + API_KEY)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        return {"_error": "HTTP %s %s" % (exc.code, exc.reason), "_detail": detail}
    except urllib.error.URLError as exc:
        return {"_error": "network unreachable",
                "_detail": str(exc.reason),
                "_hint": "is rtbit reachable? its HTTP API only opens once the "
                         "session has been restored (a few minutes after a restart)"}
    if not raw.strip():
        return {"_ok": True}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()


def _torrents(payload):
    if isinstance(payload, dict):
        return payload.get("torrents", [])
    if isinstance(payload, list):
        return payload
    return []


def _pct(stats):
    try:
        total = float(stats.get("total_bytes") or 0)
        done = float(stats.get("progress_bytes") or 0)
        return round(done * 100 / total, 1) if total else 0.0
    except (TypeError, ValueError):
        return 0.0


def _human(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return "%.1f %s" % (n, unit)
        n /= 1024
    return "%.1f PiB" % n


def _summary(t):
    stats = t.get("stats") or {}
    return {
        "id": t.get("id"),
        "name": t.get("name"),
        "category": t.get("category"),
        "tags": t.get("tags") or [],
        "state": stats.get("state"),
        "progress_pct": _pct(stats),
        "total_size": _human(stats.get("total_bytes")),
        "finished": stats.get("finished"),
        "added_on": t.get("added_on"),
        "output_folder": t.get("output_folder"),
    }


def _by_id(payload, torrent_id):
    """Find a torrent by its numeric id or by its info_hash."""
    for t in _torrents(payload):
        if str(t.get("id")) == str(torrent_id) or t.get("info_hash") == str(torrent_id):
            return t
    return None


def _call(path, method="GET", query=None, body=None, content_type=None):
    """Run a request, short-circuiting when the server is not configured."""
    err = _config_error()
    if err:
        return err
    return _request(path, method=method, query=query, body=body, content_type=content_type)


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #
@mcp.tool()
def rtbit_global_stats() -> str:
    """Global statistics of the BitTorrent client: upload/download speed, peers,
    counters (bytes downloaded/uploaded, blocked connections), uptime."""
    return json.dumps(_call("/stats"), indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_list_torrents(name_contains: str = "", category: str = "", state: str = "",
                        limit: int = 50) -> str:
    """List the torrents. Optional filters: name_contains (case-insensitive
    substring of the name), category (e.g. lidarr, radarr), state (downloading,
    paused, seeding...). Returns a compact summary (name, category, state,
    progress, size), sorted from the most recent to the oldest."""
    payload = _call("/torrents", query={"with_stats": "true"})
    if isinstance(payload, dict) and "_error" in payload:
        return json.dumps(payload, indent=2, ensure_ascii=False)
    items = _torrents(payload)
    if not isinstance(items, list):
        return json.dumps(payload, indent=2, ensure_ascii=False)
    out = []
    for t in items:
        s = t.get("stats") or {}
        if name_contains and name_contains.lower() not in str(t.get("name", "")).lower():
            continue
        if category and str(t.get("category") or "").lower() != category.lower():
            continue
        if state and str(s.get("state") or "").lower() != state.lower():
            continue
        out.append(_summary(t))
    out.sort(key=lambda x: x.get("added_on") or 0, reverse=True)
    total = len(items)
    return json.dumps({"total_torrents": total, "matches": len(out),
                       "returned": min(len(out), limit),
                       "torrents": out[:limit]}, indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_get_torrent(torrent_id: str) -> str:
    """Details of one torrent: identifier (numeric id or info_hash), metadata,
    category, tags, trackers, output folder and progress state."""
    payload = _call("/torrents", query={"with_stats": "true"})
    if isinstance(payload, dict) and "_error" in payload:
        return json.dumps(payload, indent=2, ensure_ascii=False)
    t = _by_id(payload, torrent_id)
    if t is None:
        return json.dumps({"_error": "torrent not found", "id": torrent_id}, ensure_ascii=False)
    detail = dict(t)
    trackers = detail.get("trackers")
    if isinstance(trackers, list) and len(trackers) > 10:
        detail["trackers"] = trackers[:10] + ["... (%d more)" % (len(trackers) - 10)]
    return json.dumps(detail, indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_torrent_stats(torrent_id: str) -> str:
    """Progress statistics of a torrent: bytes downloaded, total size,
    percentage, state (downloading/paused/seeding), eventual error."""
    res = _call("/torrents/%s/stats" % urllib.parse.quote(str(torrent_id)))
    return json.dumps(res, indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_peer_stats(torrent_id: str, state: str = "", limit: int = 30) -> str:
    """Peers connected to a torrent: address, client, progress, speed.
    Optional state filter (e.g. downloading, uploading, seeded)."""
    res = _call("/torrents/%s/peer_stats" % urllib.parse.quote(str(torrent_id)),
                query={"state": state or None})
    if isinstance(res, list):
        return json.dumps({"count": len(res), "peers": res[:limit]}, indent=2, ensure_ascii=False)
    return json.dumps(res, indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_torrent_files(torrent_id: str) -> str:
    """List the files of a torrent with their size."""
    res = _call("/torrents/%s/playlist" % urllib.parse.quote(str(torrent_id)))
    return json.dumps(res, indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_limits() -> str:
    """Configured download limits (speed, number of peers, slots)."""
    return json.dumps(_call("/torrents/limits"), indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_pause(torrent_id: str) -> str:
    """Pause a torrent (by numeric id or info_hash)."""
    res = _call("/torrents/%s/pause" % urllib.parse.quote(str(torrent_id)), method="POST")
    return json.dumps({"action": "pause", "id": torrent_id, "result": res},
                      indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_start(torrent_id: str) -> str:
    """Resume a torrent (by numeric id or info_hash)."""
    res = _call("/torrents/%s/start" % urllib.parse.quote(str(torrent_id)), method="POST")
    return json.dumps({"action": "start", "id": torrent_id, "result": res},
                      indent=2, ensure_ascii=False)


@mcp.tool()
def rtbit_add_magnet(magnet_uri: str, output_folder: str = "", paused: bool = False) -> str:
    """Add a torrent from a magnet link (or a .torrent URL).
    output_folder: destination directory (defaults to the client setting).
    paused: start the torrent in a paused state."""
    query = {"is_url": "true", "output_folder": output_folder or None,
             "paused": "true" if paused else None}
    res = _call("/torrents", method="POST", query=query,
                body=magnet_uri, content_type="text/plain")
    return json.dumps({"action": "add", "magnet": magnet_uri[:80], "result": res},
                      indent=2, ensure_ascii=False)


if __name__ == "__main__":
    mcp.run(transport="stdio")
