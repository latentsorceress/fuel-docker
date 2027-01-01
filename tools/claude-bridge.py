#!/usr/bin/env python3
"""Tiny HTTP bridge that lets Fuel use the `claude` CLI. Runs in its own container (tools/Dockerfile).

Why a separate container: the Claude login stays out of the web app, which only sends a prompt and a shared token.

Every request is a one-shot, leave-no-trace run:
  * `claude -p` exits when it answers (killed after a timeout)
  * --no-session-persistence, so nothing is written to ~/.claude
  * runs in a throwaway directory that is deleted afterwards
  * afterwards any file under ~/.claude named after the returned session id is removed too

Run:   ./rebuild.sh with FUEL_AI_BRIDGE_TOKEN and FUEL_CLAUDE_DIR set in .env
Env:   FUEL_AI_BRIDGE_TOKEN (required)  FUEL_BRIDGE_PORT (8765)  FUEL_BRIDGE_MODEL (haiku)  FUEL_BRIDGE_BIND (0.0.0.0)
"""
import base64
import hmac
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TOKEN = os.environ.get("FUEL_AI_BRIDGE_TOKEN", "")
PORT = int(os.environ.get("FUEL_BRIDGE_PORT", "8765"))
BIND = os.environ.get("FUEL_BRIDGE_BIND", "0.0.0.0")
MODEL = os.environ.get("FUEL_BRIDGE_MODEL", "haiku")
CLAUDE = os.environ.get("FUEL_BRIDGE_CLAUDE", shutil.which("claude") or str(Path.home() / ".local/bin/claude"))
TIMEOUT = int(os.environ.get("FUEL_BRIDGE_TIMEOUT", "150"))
CLAUDE_HOME = Path.home() / ".claude"
LOCK = threading.Lock()            # one claude process at a time
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def purge_session(session_id, cwd):
    """Remove every trace of one run: its project folder and any file named after its session id."""
    try:
        encoded = str(cwd).replace("/", "-").replace(".", "-").replace("_", "-")
        shutil.rmtree(CLAUDE_HOME / "projects" / encoded, ignore_errors=True)
    except Exception:
        pass
    if session_id and len(session_id) >= 32:
        for p in CLAUDE_HOME.rglob(f"*{session_id}*"):
            try:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
            except OSError:
                pass


def run_claude(system, text, images, schema, model=None):
    work = Path(tempfile.mkdtemp(prefix="fuel-bridge-"))
    session_id = None
    try:
        paths = []
        for n, img in enumerate(images or []):
            ext = EXT.get(img.get("mime"), "jpg")
            p = work / f"image{n + 1}.{ext}"
            p.write_bytes(base64.b64decode(img["data"]))
            paths.append(p)
        prompt = (text or "Identify the food in the image.").strip()
        if paths:
            prompt += "\n\nThe image file(s) to look at (open each with the Read tool): " + ", ".join(str(p) for p in paths)
        prompt += "\n\nRespond with ONLY one JSON object, no prose and no code fences, matching this JSON schema:\n" + json.dumps(schema)
        model = model if model in ("haiku", "sonnet", "opus") else MODEL
        cmd = [CLAUDE, "-p", "--model", model, "--output-format", "json", "--no-session-persistence",
               "--disable-slash-commands", "--strict-mcp-config", "--setting-sources", "",
               "--tools", "Read" if paths else "", "--system-prompt", system]
        if paths:
            cmd += ["--allowedTools", "Read"]
        proc = subprocess.Popen(cmd, cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, start_new_session=True)
        try:
            out, err = proc.communicate(prompt, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)          # never leave a claude process running
            proc.communicate()
            return {"error": f"claude timed out after {TIMEOUT}s"}
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        try:
            data = json.loads(out)
        except ValueError:
            return {"error": "claude returned no JSON: " + (err or out)[:200]}
        session_id = data.get("session_id")
        if data.get("is_error") or "result" not in data:
            return {"error": "claude error: " + str(data.get("result") or err)[:200]}
        usage = data.get("usage") or {}
        return {"text": data["result"], "in": usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
                + usage.get("cache_read_input_tokens", 0), "out": usage.get("output_tokens", 0)}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        purge_session(session_id, work)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        sys.stderr.write("bridge: " + fmt % a + "\n")

    def _auth(self):
        return bool(TOKEN) and hmac.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._auth():
            return self._send(401, {"error": "bad token"})
        if self.path == "/health":
            return self._send(200, {"ok": True, "model": MODEL})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._auth():
            return self._send(401, {"error": "bad token"})
        if self.path != "/complete":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length", "0"))
        if n <= 0 or n > 12_000_000:
            return self._send(413, {"error": "bad size"})
        try:
            req = json.loads(self.rfile.read(n))
            args = (req["system"], req.get("text", ""), req.get("images", []), req["schema"], req.get("model"))
        except (ValueError, KeyError):
            return self._send(400, {"error": "bad request"})
        with LOCK:
            self._send(200, run_claude(*args))


if __name__ == "__main__":
    if not TOKEN:
        sys.exit("set FUEL_AI_BRIDGE_TOKEN first (any long random string)")
    if not Path(CLAUDE).exists():
        sys.exit(f"claude CLI not found at {CLAUDE}")
    print(f"claude bridge on {BIND}:{PORT}, model {MODEL}", flush=True)
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()
