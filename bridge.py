#!/usr/bin/env python3
"""Mnemos Bridge — a token-gated HTTP face on Dave's Mnemos memory store.

Why this exists (Dave, 2026-11-18): Mnemos ships as a local stdio MCP
server, so only agents on the same machine can reach it. Dave's stack
— Muse here, the Agent37 (Hermes) workforce, members' own agents —
needs ONE shared memory: "persistent memory" is an end result the
front door sells, and it only becomes true when every agent reads and
writes the same store. This bridge is that shared door.

Design:
- POST /mcp speaks MCP streamable-HTTP style JSON-RPC. Each request
  is forwarded to a fresh `mnemos serve` stdio session (the same
  one-session-per-call pattern the local connector helper already
  uses in production). Stateless: no session ids, no streaming.
- Auth: `Authorization: Bearer <MNEMOS_BRIDGE_TOKEN>` on every /mcp
  call, compared in constant time. No token configured → 503.
- Member tokens (2026-11-30): a member's own Agent37 instance gets a
  per-member token, minted by the operator (POST /admin/member-tokens,
  house token only) and bound to exactly one person scope. A member
  token may call /mcp ONLY for its own person — the X-Mnemos-Person
  header must match the bound person, anything else is a 401. Tokens
  are stored as SHA-256 hashes in a JSON file beside the store
  (MNEMOS_MEMBER_TOKENS_FILE, default: <db dir>/member_tokens.json),
  so they survive redeploys on the volume and a file leak yields no
  usable token. DELETE /admin/member-tokens revokes. The house token
  keeps its any-person access and is never given to a member surface.
- One store: the agent identity is fixed to the household store
  (agent-id "mnemos-agent", DB at MNEMOS_DB_PATH). Callers segment
  memory with the X-Mnemos-Person and X-Mnemos-Project headers —
  Dave is person "user"; the workforce writes person "user" when it
  works for Dave, or "member-<id>" when it serves a member, so a
  member's memories never mix into Dave's.
- GET /health is unauthenticated and returns no memory content —
  only whether the bridge is configured and the store exists.
- GET /admin/memory-graph (house token only, 2026-12-03) returns one
  scope's memory graph — memories in the `mnemos memories --json`
  shape plus the typed connections between them — read-only from the
  store, for the operator memory-graph page in whoparmy. Member
  tokens are NOT accepted here.
- Logs carry method names and scopes only, never memory content.

Env: PORT (default 8377), MNEMOS_BRIDGE_TOKEN (required, >=16 chars),
MNEMOS_BIN (default "mnemos"), MNEMOS_DB_PATH (default
~/.mnemos/mnemos-agent.db), MNEMOS_MEMBER_TOKENS_FILE (default:
member_tokens.json beside the DB file).
"""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8377"))
TOKEN = os.environ.get("MNEMOS_BRIDGE_TOKEN", "").strip()
MNEMOS_BIN = os.environ.get("MNEMOS_BIN", "mnemos")
DB_PATH = os.path.expanduser(os.environ.get("MNEMOS_DB_PATH", "~/.mnemos/mnemos-agent.db"))
MEMBER_TOKENS_FILE = os.environ.get(
    "MNEMOS_MEMBER_TOKENS_FILE",
    os.path.join(os.path.dirname(DB_PATH) or ".", "member_tokens.json"),
)
AGENT_ID = "mnemos-agent"  # the household store identity — one shared memory
REQUEST_TIMEOUT = 60

_tokens_lock = threading.Lock()


def _load_member_tokens() -> dict:
    try:
        with open(MEMBER_TOKENS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_member_tokens(data: dict) -> None:
    tmp = MEMBER_TOKENS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, MEMBER_TOKENS_FILE)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mint_member_token(person: str) -> str:
    """Create (or replace) the member token for one person scope.

    Only the SHA-256 hash is stored; the token itself is returned once,
    to the operator, and never written anywhere.
    """
    token = secrets.token_urlsafe(32)
    with _tokens_lock:
        data = _load_member_tokens()
        data[person] = {"hash": _token_hash(token), "created": int(__import__("time").time())}
        _save_member_tokens(data)
    return token


def revoke_member_token(person: str) -> bool:
    with _tokens_lock:
        data = _load_member_tokens()
        if person not in data:
            return False
        del data[person]
        _save_member_tokens(data)
    return True


def member_person_for_token(presented: str) -> str | None:
    """The person a member token is bound to, or None if it matches none."""
    digest = _token_hash(presented)
    for person, rec in _load_member_tokens().items():
        if isinstance(rec, dict) and hmac.compare_digest(digest, str(rec.get("hash", ""))):
            return person
    return None

GRAPH_MAX_NODES = 400  # mirrors the /agents dashboard cap in meme-loop-engine
_GRAPH_AUTHORS = {"agent": "agent", "person": "person", "tool": "tool", "import": "import"}


def read_memory_graph(person: str, project: str) -> dict:
    """The memory graph for one scope, read straight from the store.

    Read-only (SQLite ``mode=ro``): this never creates or writes the
    store. Returns the same shape ``mnemos memories --json`` gives the
    /agents dashboard (id / words / kept / state / alive / author),
    PLUS the typed connections between the returned memories — the
    memories payload alone carries no edges, and a graph needs them.
    Only connections whose BOTH ends are in the returned set are
    included. Archived memories are counted, not drawn.
    """
    empty = {
        "person": person, "project": project,
        "memories": [], "connections": [],
        "counts": {"active": 0, "dormant": 0, "archived": 0},
        "total": 0, "truncated": False,
    }
    if not os.path.exists(DB_PATH):
        return empty
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "engrams" not in tables:
            return empty
        scope = (AGENT_ID, person, project)
        counts = {"active": 0, "dormant": 0, "archived": 0}
        for row in conn.execute(
            "SELECT state, COUNT(*) AS n FROM engrams"
            " WHERE owner_agent_id=? AND person_id=? AND project_scope=?"
            " GROUP BY state", scope,
        ):
            if row["state"] in counts:
                counts[row["state"]] = int(row["n"])
        rows = conn.execute(
            "SELECT id, content, accessibility, state, created_at, author_kind"
            " FROM engrams"
            " WHERE owner_agent_id=? AND person_id=? AND project_scope=?"
            " AND state IN ('active','dormant')"
            " ORDER BY created_at ASC LIMIT ?",
            (*scope, GRAPH_MAX_NODES + 1),
        ).fetchall()
        truncated = len(rows) > GRAPH_MAX_NODES
        rows = rows[:GRAPH_MAX_NODES]
        memories = [{
            "id": r["id"],
            "words": (r["content"] or "").strip(),
            "kept": r["created_at"],
            "state": r["state"],
            "alive": round(min(1.0, max(0.0, float(r["accessibility"] or 0.0))), 3),
            "author": _GRAPH_AUTHORS.get(r["author_kind"] or "", "unknown"),
        } for r in rows]
        connections = []
        ids = [m["id"] for m in memories]
        if ids and "connections" in tables:
            marks = ",".join("?" for _ in ids)
            for r in conn.execute(
                f"SELECT source_id, target_id, relation, strength FROM connections"
                f" WHERE source_id IN ({marks}) AND target_id IN ({marks})",
                (*ids, *ids),
            ):
                connections.append({
                    "source": r["source_id"], "target": r["target_id"],
                    "relation": r["relation"], "strength": r["strength"],
                })
        return {
            "person": person, "project": project,
            "memories": memories, "connections": connections,
            "counts": counts,
            "total": counts["active"] + counts["dormant"],
            "truncated": truncated,
        }
    finally:
        conn.close()


INIT_MESSAGE = {
    "jsonrpc": "2.0",
    "id": "__bridge_init",
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "mnemos-bridge", "version": "1.0.0"},
    },
}


def run_session(message: dict, person: str, project: str) -> dict | None:
    """Forward one JSON-RPC message to a fresh mnemos stdio session.

    Returns the response object for the message's id, or None for a
    notification (no id — nothing to return).
    """
    cmd = [
        MNEMOS_BIN, "serve",
        "--db-path", DB_PATH,
        "--agent-id", AGENT_ID,
        "--person-id", person,
        "--project-scope", project,
    ]
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        is_notification = "id" not in message
        if message.get("method") != "initialize":
            proc.stdin.write(json.dumps(INIT_MESSAGE) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        if is_notification:
            return None
        want_id = message.get("id")
        for line in proc.stdout:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("id") == want_id:
                return obj
        raise RuntimeError("mnemos session ended without a response")
    finally:
        try:
            proc.stdin.close()  # type: ignore[union-attr]
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # keep stdout clean
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, code: int, payload: dict | None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _error(self, code: int, message: str) -> None:
        self._send_json(code, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": message}})

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path.rstrip("/")
        if path in ("/health", ""):
            self._send_json(200, {
                "ok": True,
                "configured": bool(TOKEN and len(TOKEN) >= 16),
                "storePath": DB_PATH,
                "storeExists": os.path.exists(DB_PATH),
                "memberTokens": len(_load_member_tokens()),
            })
        elif path == "/admin/memory-graph":
            # The memory graph (memories + their connections) for one
            # scope. HOUSE TOKEN ONLY — a member token never reads a
            # graph, not even its own scope's: this feeds the operator
            # dashboard in whoparmy (/admin/memory-graph), whose own
            # operator gate decides who sees it. Logs carry the scope
            # only, never memory content.
            if not TOKEN or len(TOKEN) < 16:
                self._error(503, "bridge not configured (MNEMOS_BRIDGE_TOKEN missing)")
                return
            if not self._house_authorized():
                self._error(401, "unauthorized")
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            person = (qs.get("person", ["user"])[0] or "user").strip()[:80] or "user"
            project = (qs.get("project", ["global"])[0] or "global").strip()[:80] or "global"
            sys.stderr.write("memory-graph person=%s project=%s\n" % (person, project))
            try:
                graph = read_memory_graph(person, project)
            except Exception as err:  # store read failure — shape, not content
                self._error(502, f"memory graph read failed: {type(err).__name__}")
                return
            self._send_json(200, {"ok": True, **graph})
        else:
            self._error(404, "not found")

    def _house_authorized(self) -> bool:
        auth = self.headers.get("Authorization", "")
        presented = auth[7:] if auth.startswith("Bearer ") else ""
        return bool(presented) and hmac.compare_digest(presented, TOKEN)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(body, dict):
            raise ValueError("expected a JSON object")
        return body

    def _admin_member_tokens(self) -> None:
        """Mint or revoke a per-member token. House token only."""
        if not TOKEN or len(TOKEN) < 16:
            self._error(503, "bridge not configured (MNEMOS_BRIDGE_TOKEN missing)")
            return
        if not self._house_authorized():
            self._error(401, "unauthorized")
            return
        try:
            body = self._read_json_body()
        except Exception:
            self._error(400, "bad request")
            return
        person = str(body.get("person") or "").strip()[:80]
        if not person or person == "user":
            self._error(400, "a member token needs a non-house person scope")
            return
        token = mint_member_token(person)
        sys.stderr.write("admin mint member token person=%s\n" % person)
        self._send_json(200, {"ok": True, "person": person, "token": token})

    def do_DELETE(self) -> None:
        if self.path.rstrip("/") != "/admin/member-tokens":
            self._error(404, "not found")
            return
        if not TOKEN or len(TOKEN) < 16:
            self._error(503, "bridge not configured (MNEMOS_BRIDGE_TOKEN missing)")
            return
        if not self._house_authorized():
            self._error(401, "unauthorized")
            return
        try:
            body = self._read_json_body()
        except Exception:
            self._error(400, "bad request")
            return
        person = str(body.get("person") or "").strip()[:80]
        removed = revoke_member_token(person) if person else False
        sys.stderr.write("admin revoke member token person=%s removed=%s\n" % (person, removed))
        self._send_json(200, {"ok": True, "person": person, "revoked": removed})

    def do_POST(self) -> None:
        if self.path.rstrip("/") == "/admin/member-tokens":
            self._admin_member_tokens()
            return
        if self.path.rstrip("/") != "/mcp":
            self._error(404, "not found")
            return
        if not TOKEN or len(TOKEN) < 16:
            self._error(503, "bridge not configured (MNEMOS_BRIDGE_TOKEN missing)")
            return
        auth = self.headers.get("Authorization", "")
        presented = auth[7:] if auth.startswith("Bearer ") else ""
        person = (self.headers.get("X-Mnemos-Person") or "user").strip()[:80] or "user"
        if presented and hmac.compare_digest(presented, TOKEN):
            pass  # house token: any person scope
        elif presented:
            bound = member_person_for_token(presented)
            if bound is None or bound != person:
                self._error(401, "unauthorized")
                return
        else:
            self._error(401, "unauthorized")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            message = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(message, dict) or "method" not in message:
                raise ValueError("expected a JSON-RPC message object")
        except Exception:
            self._error(400, "bad request")
            return
        person = (self.headers.get("X-Mnemos-Person") or "user").strip()[:80] or "user"
        project = (self.headers.get("X-Mnemos-Project") or "global").strip()[:80] or "global"
        sys.stderr.write("mcp method=%s person=%s project=%s\n" % (message.get("method"), person, project))
        try:
            result = run_session(message, person, project)
        except Exception as err:  # session failure — report shape, not content
            self._error(502, f"mnemos session failed: {type(err).__name__}")
            return
        if result is None:
            self._send_json(202, None)
        else:
            self._send_json(200, result)


if __name__ == "__main__":
    if not TOKEN or len(TOKEN) < 16:
        sys.stderr.write("WARNING: MNEMOS_BRIDGE_TOKEN unset/short — /mcp will answer 503\n")
    sys.stderr.write(f"mnemos-bridge on :{PORT} (db {DB_PATH})\n")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
