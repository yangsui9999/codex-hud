"""Codex HUD. Adapted from OpenAI's create-statusline sample with custom layout and metrics."""

from contextlib import closing
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat
import subprocess
import sys
import time


URI = "ui://codex-hud/footer"
TOOL = {
    "name": "statusline",
    "title": "Codex HUD",
    "description": "Display model, workspace, context, quota and session usage in the footer.",
    "inputSchema": {"type": "object", "properties": {}},
    "_meta": {
        "openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}
    },
}


# sRGB foregrounds sampled from the AGY HUD reference.
TEXT, BLUE, GOLD = "#e6edf3", "#58a6ff", "#d29922"
PURPLE, GREEN, ORANGE = "#bc8cff", "#3fb950", "#ee8957"
# Gruvbox meter bands, with a fill and an empty track at each threshold.
CONTEXT_COLORS = (
    (90, "#fb4934", "#57352f"),
    (75, "#fe8019", "#53392b"),
    (50, "#fabd2f", "#4d432d"),
    (0, "#b8bb26", "#374431"),
)
QUOTA_COLORS = (
    (90, "#f85149", "#482124"),
    (75, ORANGE, "#452f27"),
    (50, GOLD, "#3e331a"),
    (0, GREEN, "#1a3b25"),
)
# Monochrome Nerd Font glyphs for model, directory and Git branch.
BRAIN, FOLDER, BRANCH = "\U000f09d1", "\uf07c", "\uf126"
GIT_CACHE = {}
GIT_TTL = 5.0


def mapping(value):
    return value if isinstance(value, dict) else {}


def label(value, limit=40):
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    value = "".join(ch for ch in value if ch.isprintable())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def supports_layout(version):
    # 0.173 has row and hex RGB. The col and maxLines schema ships in 0.174.
    if not isinstance(version, str):
        return False
    match = re.fullmatch(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?:\+[\w.-]+)?", version)
    return bool(match and tuple(map(int, match.groups())) >= (0, 174, 0))


def git_value(cwd, *args):
    # These two plumbing commands only inspect local repository metadata.
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
    try:
        proc = subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=0.2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return os.fsdecode(proc.stdout).rstrip("\n") if proc.returncode == 0 else ""


def workspace_fields(cwd):
    if not isinstance(cwd, str) or not cwd or "\x00" in cwd or len(cwd) > 4096:
        return "", ""
    if not os.path.isabs(cwd):
        path = PureWindowsPath(cwd)
        return (label(path.name), "") if path.is_absolute() else ("", "")
    entry = GIT_CACHE.get(cwd)
    if entry and time.monotonic() < entry[0]:
        return entry[1]
    root = git_value(cwd, "rev-parse", "--show-toplevel")
    project = label(os.path.basename(os.path.normpath(root or cwd)))
    ref = git_value(cwd, "symbolic-ref", "--quiet", "HEAD") if root else ""
    branch = label(ref[len("refs/heads/"):]) if ref.startswith("refs/heads/") else ""
    fields = (project, branch)
    if cwd not in GIT_CACHE and len(GIT_CACHE) >= 32:
        del GIT_CACHE[next(iter(GIT_CACHE))]
    GIT_CACHE[cwd] = (time.monotonic() + GIT_TTL, fields)
    return fields


def number(value):
    # Snapshot counters and timestamps fit in a u64. Reject booleans, NaNs and negatives.
    if type(value) in (int, float) and 0 <= value <= 2**64 - 1:
        return value
    return None


def count(value):
    return number(value) if type(value) is int else None


def compact(value):
    if value < 1000:
        return str(value)
    for suffix in ("k", "M", "B", "T"):
        value /= 1000
        if value < 999.5 or suffix == "T":
            decimals = 2 if value < 10 else 1 if value < 100 else 0
            digits = f"{value:.{decimals}f}"
            return (digits.rstrip("0").rstrip(".") if decimals else digits) + suffix


def percentage(value):
    if 0 < value < 0.1:
        return "<0.1%"
    # Truncate so a green 49.99% reading cannot acquire a yellow 50% label.
    tenths = math.floor(value * 10) / 10
    return f"{tenths:.1f}".removesuffix(".0") + "%"


def join_groups(*groups):
    spans = []
    for group in groups:
        if group:
            if spans:
                spans.append((" │ ", TEXT))
            spans.extend(group)
    return spans


def identity_row(thread, icons):
    model = mapping(thread.get("model"))
    name = label(model.get("display_name")) or label(model.get("id"))
    effort = label(model.get("reasoning_level"))
    effort = "Extra High" if effort == "xhigh" else effort.capitalize()
    identity = []
    if name:
        identity.append(((BRAIN + " " if icons else "") + name, BLUE))
    if effort:
        identity.append((f" ({effort})" if name else effort, BLUE))
    project, branch = workspace_fields(mapping(thread.get("workspace")).get("cwd"))
    state = label(mapping(thread.get("agent")).get("state"))
    state_color = {"ready": GREEN, "working": BLUE, "thinking": PURPLE}.get(state, ORANGE)
    return join_groups(
        identity,
        [((FOLDER + " " if icons else "") + project, GOLD)] if project else [],
        [((BRANCH + " " if icons else "git ") + branch, PURPLE)] if branch else [],
        [(state.capitalize(), state_color)] if state else [],
    )


def meter(pct, width, track_glyph, colors):
    # Round to whole terminal cells. Only the bar is capped at a full window.
    full = int(min(pct, 100) * width / 100 + 0.5)
    for threshold, fill, track in colors:
        if pct >= threshold:
            return [("█" * full, fill), (track_glyph * (width - full), track)]


def context_field(context, track_glyph, brief=False):
    used = count(context.get("used_tokens"))
    window = count(context.get("context_window_size"))
    if used is not None and window:
        pct = used * 100 / window
        rounded = math.floor(pct + 0.5)
        # Show a fractional value when rounding would suggest a new threshold or zero.
        at_boundary = pct < rounded and rounded in (50, 75, 90, 100)
        pct_text = percentage(pct) if at_boundary or (pct > 0 and rounded == 0) else f"{rounded}%"
    else:
        pct = number(context.get("used_percentage"))
        pct_text = percentage(pct) if pct is not None else ""
    if pct is None and used is None and not window:
        return []
    spans = [("Ctx" if brief else "Context", TEXT)]
    if pct is not None:
        if track_glyph:
            spans.append((" ", TEXT))
            spans.extend(meter(pct, 10, track_glyph, CONTEXT_COLORS))
        spans.append((" " + pct_text, TEXT))
        if brief:
            return spans
    if used is not None and window:
        spans.append((f" ({compact(used)}/{compact(window)})", TEXT))
    elif used is not None:
        spans.append((" " + compact(used), TEXT))
    elif window:
        spans.append((" window " + compact(window), TEXT))
    return spans


def countdown(seconds):
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    days, hour = divmod(hours, 24)
    if days:
        return f"{days}d {hour}h"
    if hours:
        return f"{hours}h {minute}m"
    if minutes:
        return f"{minutes}m"
    return f"{sec}s"


def last_quota_event(lines):
    """Return the newest complete Codex quota event in this block, including explicit clears."""
    for line in reversed(lines):
        if b'"token_count"' not in line[:512] or b'"event_msg"' not in line[:512]:
            continue
        try:
            event = json.loads(line)
            payload = mapping(event.get("payload"))
            if event.get("type") != "event_msg" or payload.get("type") != "token_count":
                continue
            pool = mapping(payload.get("rate_limits"))
            if pool.get("limit_id") != "codex":
                continue
            timestamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
            return timestamp, (mapping(pool.get("primary")), mapping(pool.get("secondary")))
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
            continue
    return None


class RolloutQuota:
    """Tail the displayed rollout, bounding cold startup and catch-up work per footer read."""

    block_size = 512 * 1024

    def __init__(self, path):
        self.path = path
        self.key = None
        self.offset = 0
        self.partial = b""
        self.sample = None
        self.mtime = None

    def read(self):
        fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return None
            size = info.st_size
            key = (info.st_dev, info.st_ino)
            if key != self.key or size < self.offset or (size == self.offset and self.mtime != info.st_mtime_ns):
                self.key, self.offset, self.partial, self.sample = key, 0, b"", None
            self.mtime = info.st_mtime_ns
            if size == self.offset:
                return self.sample
            if size - self.offset > self.block_size:
                # A current event near EOF lets us skip even a multi-GB history.
                stream.seek(size - self.block_size)
                tail = stream.read(self.block_size).split(b"\n")
                latest = last_quota_event(tail[1:-1])
                if latest is not None:
                    self.offset, self.partial, self.sample = size, tail[-1], latest
                    return latest
            stream.seek(self.offset)
            chunk = stream.read(min(size - self.offset, self.block_size))
            self.offset += len(chunk)
            lines = chunk.split(b"\n")
            if self.partial is None:
                # Discard the rest of an oversized, unrelated transcript line.
                if len(lines) == 1:
                    return self.sample if self.offset == size else None
                lines.pop(0)
            else:
                lines[0] = self.partial + lines[0]
            partial = lines.pop()
            self.partial = partial if len(partial) < self.block_size else None
            latest = last_quota_event(lines)
            if latest is not None:
                self.sample = latest
            return self.sample if self.offset == size else None


reader_for_rollout = lru_cache(maxsize=8)(RolloutQuota)


def thread_quota_account(thread):
    tid = thread.get("id")
    provider = mapping(thread.get("model")).get("provider")
    if not isinstance(provider, str) or not provider or provider == "openai":
        return {}
    if not isinstance(tid, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", tid):
        return {}
    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
        db_path = home / "state_5.sqlite"
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=0.025)) as db:
            row = db.execute("SELECT rollout_path, created_at FROM threads WHERE id=? AND model_provider=?",
                             (tid, provider)).fetchone()
        if not row or not isinstance(row[0], str):
            return {}
        path = Path(row[0]).resolve()
        if (not path.name.startswith("rollout-") or not path.name.endswith("-" + tid + ".jsonl")
                or not any(path.is_relative_to(home / d) for d in ("sessions", "archived_sessions"))):
            return {}
        sample = reader_for_rollout(path).read()
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return {}
    if sample is None or not isinstance(row[1], (float, int)) or sample[0] < row[1]:
        return {}
    observed, windows = sample
    now = time.time()
    pool = {"limit_id": "codex"}
    for key, window in zip(("primary_limit", "secondary_limit"), windows):
        minutes = count(window.get("window_minutes"))
        if minutes not in (300, 10080):
            continue
        reset = count(window.get("resets_at"))
        if now < (reset if reset is not None else observed + minutes * 60):
            pool[key] = window
    return {"rate_limits": [pool]}


def quota_fields(account, track_glyph, brief=False):
    pools = account.get("rate_limits")
    if not isinstance(pools, list):
        return []
    pools = [pool for pool in pools if isinstance(pool, dict)]
    # A dedicated model/review pool can appear before the account-wide Codex pool.
    candidates = [p for p in pools if p.get("limit_id") == "codex"] or pools
    if len(candidates) != 1:
        return []
    pool = candidates[0]
    windows = [mapping(pool.get(k)) for k in ("primary_limit", "secondary_limit")]
    available = []
    for duration, title in ((300, "5h"), (10080, "7d")):
        matches = [w for w in windows if w.get("window_minutes") == duration]
        if len(matches) != 1:
            continue
        window = matches[0]
        pct = number(window.get("used_percent"))
        reset = count(window.get("resets_at"))
        if pct is not None or reset is not None:
            available.append((title, pct, reset))
    fields = []
    single = len(available) == 1
    now = int(time.time())
    for title, pct, reset in available:
        spans = [(title + " ", TEXT)] if single or not track_glyph else []
        if pct is not None:
            if track_glyph:
                spans.extend(meter(pct, 8 if single else 10, track_glyph, QUOTA_COLORS))
            spans.append(((" " if track_glyph else "") + percentage(pct), TEXT))
        if reset is not None and (not brief or pct is None):
            prefix = " " if pct is not None else ""
            spans.append((prefix + "(↻ " + countdown(max(0, reset - now)) + ")", TEXT))
        fields.append(spans)
    if fields and track_glyph:
        fields[0].insert(0, ("Usage ", TEXT))
    return fields


def footer_columns():
    # MCP stdio is piped. An embedded local Codex can still share its controlling terminal.
    try:
        fd = os.open(os.ctermid(), os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            columns = os.get_terminal_size(fd).columns
        finally:
            os.close(fd)
    except (AttributeError, OSError):
        return None
    return max(1, columns - 2) if columns > 0 else None


def metrics_row(context, account, track, columns):
    # The metrics consist of single-column glyphs and ASCII numbers/labels.
    for glyph, short_context, short_quota in ((track, False, False), (None, False, False),
                                              (None, True, False), (None, True, True)):
        fields = join_groups(context_field(context, glyph, short_context),
                             *quota_fields(account, glyph, short_quota))
        if columns is None or sum(len(s) for s, _ in fields) <= columns:
            return fields
    return fields


def session_row(usage):
    total = mapping(usage.get("total"))
    inputs = count(total.get("total_input_tokens"))
    outputs = count(total.get("output_tokens"))
    cached = count(total.get("cache_read_input_tokens"))
    tokens = []
    if inputs is not None or outputs is not None:
        tokens.append(("Tokens ", TEXT))
    complete = inputs is not None and outputs is not None
    if complete:
        # Codex includes cache reads and writes in total_input_tokens.
        tokens.append((compact(inputs + outputs) + " [", TEXT))
    if inputs is not None:
        tokens.append(("in " + compact(inputs), TEXT))
    if inputs and cached is not None and cached <= inputs:
        tokens.append((" (" + percentage(100 * cached / inputs) + " cached)", GREEN))
    if complete:
        tokens.append((" · ", TEXT))
    if outputs is not None:
        tokens.append(("out " + compact(outputs), TEXT))
    if complete:
        tokens.append(("]", TEXT))
    cost = mapping(usage.get("cost"))
    usd = number(cost.get("total_cost_usd"))
    credits = number(cost.get("total_credits"))
    price = ""
    if usd is not None:
        price = "<$0.0001" if 0 < usd < 0.0001 else f"${usd:.4f}".rstrip("0").rstrip(".")
    elif credits is not None:
        price = f"{credits:g} cr"
    return join_groups(tokens, [("Cost " + price, TEXT)] if price else [])


def render(state):
    thread = mapping(state.get("thread"))
    usage = mapping(thread.get("usage"))
    modern = supports_layout(mapping(state.get("app")).get("cli_version"))
    track = "█" if modern else "░"
    account = mapping(state.get("account"))
    if not account.get("rate_limits"):
        account = thread_quota_account(thread)
    rows = [
        identity_row(thread, modern),
        metrics_row(mapping(usage.get("context")), account, track, footer_columns() if modern else None),
        session_row(usage),
    ]
    if not modern:
        return "\n".join("".join(s for s, _ in fields) for fields in rows)

    children = []
    for fields in rows:
        spans = [{"type": "text", "props": {"color": color}, "children": [value]}
                 for value, color in fields if value]
        # Codex trims trailing empty rows. A blank Braille cell reserves their height.
        block = {"type": "text", "props": {"maxLines": 1, "color": TEXT},
                 "children": spans or ["\u2800"]}
        children.append({"type": "row", "props": {"gap": 0, "wrap": "nowrap"}, "children": [block]})
    return {"type": "col", "props": {"gap": 0}, "children": children}


def respond(method, params):
    if method == "initialize":
        return {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "codex-hud", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        if params.get("name") != TOOL["name"]:
            raise ValueError("Unknown tool name")
        return {
            "content": [{"type": "text", "text": f"The statusline resource is {URI}."}]
        }
    if method == "resources/list":
        return {
            "resources": [
                {"name": "footer", "uri": URI, "mimeType": "application/json"}
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise FileNotFoundError("Unknown resource URI")
        meta = mapping(params.get("_meta"))
        state = mapping(meta.get("com.openai/codex-statusline-state"))
        return {
            "contents": [
                {
                    "uri": URI,
                    "mimeType": "application/json",
                    "text": json.dumps(render(state), ensure_ascii=False),
                }
            ]
        }
    raise KeyError(method)


def main():
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            request = json.loads(line)
            if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
                    or not isinstance(request.get("method"), str)
                    or ("id" in request and type(request["id"]) not in (int, str))):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in request:
                continue
            else:
                reply["id"] = request["id"]
                params = request.get("params", {})
                if not isinstance(params, dict):
                    raise ValueError("Expected object parameters")
                reply["result"] = respond(request["method"], params)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except FileNotFoundError:
            reply["error"] = {"code": -32002, "message": "Resource not found"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        except (TypeError, ValueError, AttributeError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
