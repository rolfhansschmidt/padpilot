from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, FormData, WSMsgType, web

MAX_TEXT_SIZE = 2 * 1024 * 1024
MAX_FILE_SIZE = 100 * 1024 * 1024
UPLOAD_URL = "https://tmpfiles.org/api/v1/upload"
STATE_KEY = web.AppKey("state", dict)

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shared Pad</title>
<style>
  * { box-sizing: border-box; }
  html, body { width: 100%; height: 100%; margin: 0; background: #111; }
  textarea {
    display: block; width: 100%; height: 100%; margin: 0; padding: 18px;
    resize: none; border: 0; outline: 0; background: #111; color: #eee;
    font: 17px/1.5 ui-monospace, SFMono-Regular, Consolas, monospace;
  }
  textarea.file-hover { outline: 2px dashed #aaa; outline-offset: -6px; }
  #upload-status {
    position: fixed; top: 8px; right: 10px; max-width: calc(100% - 20px);
    padding: 4px 8px; border-radius: 12px; background: #222; color: #eee;
    font: 12px system-ui, sans-serif; overflow-wrap: anywhere; pointer-events: none;
  }
  #upload-status:empty { padding: 0; }
  #status {
    position: fixed; right: 10px; bottom: 8px; padding: 4px 8px;
    border-radius: 12px; background: #222c; color: #aaa;
    font: 11px system-ui, sans-serif; pointer-events: none;
  }
</style>
</head>
<body>
<textarea id="pad" autofocus readonly spellcheck="true" aria-label="Globally shared text"></textarea>
<div id="status">connecting</div>
<div id="upload-status" role="status"></div>
<script>
(() => {
  const pad = document.getElementById('pad');
  const status = document.getElementById('status');
  const uploadStatus = document.getElementById('upload-status');
  let socket, timer, latest, retry = 500;
  let dirty = false, saving = false, composing = false;
  let uploadQueue = Promise.resolve();

  function showState() {
    if (!latest || dirty || saving || composing || timer || pad.value === latest.text) return;
    const start = pad.selectionStart, end = pad.selectionEnd, direction = pad.selectionDirection;
    pad.value = latest.text;
    pad.setSelectionRange(Math.min(start, pad.value.length), Math.min(end, pad.value.length), direction);
  }

  function saveEdit() {
    if (!dirty) {
      showState();
      return;
    }
    if (saving || composing || !latest || socket.readyState !== WebSocket.OPEN) return;
    socket.send(JSON.stringify({type: 'update', text: pad.value, ack: true}));
    dirty = false;
    saving = true;
  }

  function scheduleSave() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      timer = undefined;
      saveEdit();
    }, 75);
  }

  function connect() {
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    socket = new WebSocket(`${scheme}//${location.host}/ws`);
    socket.onmessage = event => {
      const message = JSON.parse(event.data);
      if (message.type === 'error') {
        const hasNewerEdit = dirty;
        saving = false;
        dirty = true;
        status.textContent = message.message;
        if (hasNewerEdit && !timer) saveEdit();
        return;
      }
      if (message.type !== 'state') return;
      const initial = !latest;
      if (initial || message.revision > latest.revision) latest = message;
      if (initial || message.saved) status.textContent = 'live';
      if (initial) {
        retry = 500;
        pad.readOnly = false;
      }
      if (message.saved) saving = false;
      if ((initial || message.saved) && !timer) saveEdit();
      showState();
    };
    socket.onclose = () => {
      if (saving) dirty = true;
      saving = false;
      latest = undefined;
      status.textContent = 'reconnecting';
      setTimeout(connect, retry);
      retry = Math.min(retry * 2, 5000);
    };
    socket.onerror = () => socket.close();
  }

  async function uploadFiles(files) {
    const errors = [];
    for (const [index, file] of files.entries()) {
      uploadStatus.textContent = `Uploading ${index + 1} of ${files.length} to TmpFiles.org…`;
      try {
        const form = new FormData();
        form.append('file', file);
        const response = await fetch('/upload', {method: 'POST', body: form});
        const result = await response.json().catch(() => null);
        if (!response.ok) {
          const fallback = response.status === 413 ? 'File exceeds 100 MiB' : `Upload failed (${response.status})`;
          throw new Error(result?.error || fallback);
        }
      } catch (error) {
        errors.push(`${file.name}: ${error.message}`);
      }
    }
    uploadStatus.textContent = errors.length ? errors.join(' · ') : 'Links added to the pad. Files expire after 48 hours.';
  }

  pad.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    pad.classList.add('file-hover');
  });
  pad.addEventListener('dragleave', () => pad.classList.remove('file-hover'));
  pad.addEventListener('drop', event => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    pad.classList.remove('file-hover');
    const files = Array.from(event.dataTransfer.files);
    if (files.length) uploadQueue = uploadQueue.then(() => uploadFiles(files));
  });

  pad.addEventListener('compositionstart', () => { composing = true; });
  pad.addEventListener('compositionend', () => {
    composing = false;
    scheduleSave();
  });
  pad.addEventListener('input', () => {
    dirty = true;
    if (!composing) scheduleSave();
  });
  connect();
})();
</script>
</body>
</html>"""


async def index(_request: web.Request) -> web.Response:
    return web.Response(text=PAGE, content_type="text/html", headers={"Cache-Control": "no-store"})


def save_text(state: dict, text: str) -> dict:
    temporary = state["path"].with_suffix(".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, state["path"])
    state["text"] = text
    state["revision"] += 1
    return {"type": "state", "text": text, "revision": state["revision"]}


async def broadcast(state: dict, update: dict, sender: web.WebSocketResponse | None = None) -> None:
    for client in tuple(state["clients"]):
        try:
            message = {**update, "saved": True} if client is sender else update
            await client.send_json(message)
        except (ConnectionError, RuntimeError):
            state["clients"].discard(client)


async def upload(request: web.Request) -> web.Response:
    if request.content_type != "multipart/form-data":
        return web.json_response({"error": "Expected a file upload"}, status=400)
    try:
        fields = await request.post()
    except web.HTTPRequestEntityTooLarge:
        return web.json_response({"error": "File exceeds 100 MiB"}, status=413)
    except ValueError:
        return web.json_response({"error": "Invalid file upload"}, status=400)
    file = fields.get("file")
    if len(fields) != 1 or not isinstance(file, web.FileField):
        return web.json_response({"error": "Expected one file"}, status=400)
    if file.file.seek(0, os.SEEK_END) > MAX_FILE_SIZE:
        return web.json_response({"error": "File exceeds 100 MiB"}, status=413)
    file.file.seek(0)

    form = FormData()
    form.add_field("expire", "172800")
    form.add_field("file", file.file, filename=file.filename, content_type="application/octet-stream")
    try:
        async with ClientSession(timeout=ClientTimeout(total=180, connect=10)) as session:
            async with session.post(UPLOAD_URL, data=form, allow_redirects=False) as response:
                if response.status != 200:
                    return web.json_response({"error": f"TmpFiles.org returned HTTP {response.status}"}, status=502)
                result = await response.json()
                url = result["data"]["url"]
                if result["status"] != "success" or not isinstance(url, str) or not url.startswith("https://tmpfiles.org/"):
                    raise ValueError("Invalid upload response")
    except TimeoutError:
        return web.json_response({"error": "TmpFiles.org timed out"}, status=504)
    except (ClientError, ValueError, KeyError, TypeError):
        return web.json_response({"error": "Could not get a link from TmpFiles.org"}, status=502)

    state = request.app[STATE_KEY]
    async with state["lock"]:
        text = state["text"]
        separator = "\n" if text and not text.endswith("\n") else ""
        text = text + separator + url
        if len(text.encode("utf-8")) > MAX_TEXT_SIZE:
            return web.json_response({"error": "The pad is full"}, status=409)
        update = save_text(state, text)
    await broadcast(state, update)
    return web.json_response({"url": url})


async def websocket(request: web.Request) -> web.WebSocketResponse:
    state = request.app[STATE_KEY]
    # A byte of text can take up to six bytes when escaped in JSON.
    ws = web.WebSocketResponse(heartbeat=25, max_msg_size=6 * MAX_TEXT_SIZE + 1024)
    await ws.prepare(request)
    state["clients"].add(ws)
    await ws.send_json({"type": "state", "text": state["text"], "revision": state["revision"]})
    try:
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                continue
            try:
                payload = json.loads(message.data)
            except json.JSONDecodeError:
                continue
            text = payload.get("text")
            if payload.get("type") != "update" or not isinstance(text, str):
                continue
            if len(text.encode("utf-8")) > MAX_TEXT_SIZE:
                await ws.send_json({"type": "error", "message": "Text exceeds 2 MiB"})
                continue
            async with state["lock"]:
                update = save_text(state, text)
            await broadcast(state, update, sender=ws if payload.get("ack") is True else None)
    finally:
        state["clients"].discard(ws)
    return ws


async def health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


def create_app() -> web.Application:
    state_path = Path(os.getenv("STATE_FILE", "/var/lib/shared-pad/content.txt"))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    app = web.Application(client_max_size=MAX_FILE_SIZE + 1024 * 1024)
    app[STATE_KEY] = {
        "text": state_path.read_text(encoding="utf-8") if state_path.exists() else "",
        "revision": 0,
        "clients": set(),
        "lock": asyncio.Lock(),
        "path": state_path,
    }
    app.router.add_get("/", index)
    app.router.add_get("/ws", websocket)
    app.router.add_post("/upload", upload)
    app.router.add_get("/health", health)
    return app


def main() -> None:
    web.run_app(create_app(), host="127.0.0.1", port=int(os.getenv("PORT", "8097")))
