"""Hermuse voice call backend (added 2026-12-22).

Backs the Hermuse voice-call page served by the dashboard plugin at
``GET /api/plugins/hermuse/voice/call``. Same local pipeline as the
Hermes WebUI /voice page, but packaged as part of the Hermuse plugin
(the user's request: build the call into "something like Hermuse",
since the Telegram Bot API has no voice-call primitive).

Pipeline (all local, self-hosted on the main PC):
  user audio --POST /voice/transcribe--> faster-whisper server
      (OpenAI-compatible, http://127.0.0.1:8089/v1, ~/whisper-server)
  reply text --POST /voice/turn--> Hermes gateway API server
      (OpenAI-compatible, http://127.0.0.1:8642/v1, model "hermes-agent",
       key from HERMES_HOME/.env API_SERVER_KEY, read server-side only)
  reply text --POST /voice/speak--> Irodori-TTS server
      (OpenAI-compatible, http://127.0.0.1:8088/v1, ~/irodori-tts-server)

Upstream API keys are read server-side from each service's own .env
file at request time; they are never sent to the browser or logged.
"""

from __future__ import annotations

import json
import urllib.request
import uuid
from pathlib import Path

STT_BASE = "http://127.0.0.1:8089/v1"
TTS_BASE = "http://127.0.0.1:8088/v1"
GATEWAY_BASE = "http://127.0.0.1:8642/v1"
STT_ENV = Path.home() / "whisper-server" / ".env"
TTS_ENV = Path.home() / "irodori-tts-server" / ".env"
MAX_SPEAK_CHARS = 1200
MAX_HISTORY = 20
TURN_TIMEOUT_S = 300

VOICE_SYSTEM_NOTE = (
    "あなたは今、ユーザーと音声通話で話しています。返答はそのまま音声で読み上げられます。"
    "1〜3文程度の短い文で、マークダウン・箇条書き・表・コードブロックを使わず、"
    "自然な話し言葉で答えてください。数字や固有名は聞き取りやすい形で一度だけ言ってください。"
)

_EXT_BY_MIME = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
}


def _env_value(path: Path, name: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _gateway_key(hermes_home: Path) -> str:
    return _env_value(Path(hermes_home) / ".env", "API_SERVER_KEY")


def transcribe_bytes(data: bytes, filename: str, mime: str) -> str:
    """Send audio to the local faster-whisper server; return transcript."""
    key = _env_value(STT_ENV, "WHISPER_API_KEY")
    model = _env_value(STT_ENV, "WHISPER_MODEL") or "large-v3-turbo"
    boundary = "----hermusevoice" + uuid.uuid4().hex
    parts = []

    def field(name: str, value: str) -> None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        )

    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime or 'application/octet-stream'}\r\n\r\n".encode("utf-8")
        + data
        + b"\r\n"
    )
    field("model", model)
    field("language", "ja")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)
    req = urllib.request.Request(
        STT_BASE + "/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return str(payload.get("text") or "").strip()


def speak_bytes(text: str) -> bytes:
    """Synthesize reply text with the local Irodori-TTS server (WAV)."""
    key = _env_value(TTS_ENV, "IRODORI_API_KEY")
    body = json.dumps(
        {
            "model": "irodori-tts",
            "input": text[:MAX_SPEAK_CHARS],
            "voice": "none",
            "response_format": "wav",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        TTS_BASE + "/audio/speech",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def turn_reply(hermes_home: Path, history: list, text: str) -> str:
    """One Hermes reply via the gateway API server (OpenAI-compatible).

    The gateway call is stateless, so the client-side conversation
    history is replayed each turn, headed by the voice style note.
    """
    key = _gateway_key(hermes_home)
    if not key:
        raise RuntimeError("gateway API key not configured")
    messages = [{"role": "system", "content": VOICE_SYSTEM_NOTE}]
    for item in (history or [])[-MAX_HISTORY:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": text})
    body = json.dumps(
        {"model": "hermes-agent", "messages": messages}
    ).encode("utf-8")
    req = urllib.request.Request(
        GATEWAY_BASE + "/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TURN_TIMEOUT_S) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    choices = payload.get("choices") or []
    if not choices:
        return ""
    content = (choices[0].get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content).strip()


def status(hermes_home: Path) -> dict:
    """Light reachability checks for the three upstreams (no secrets out)."""
    out = {}
    checks = [
        ("stt", STT_BASE + "/models", _env_value(STT_ENV, "WHISPER_API_KEY")),
        ("tts", TTS_BASE + "/models", _env_value(TTS_ENV, "IRODORI_API_KEY")),
        ("gateway", GATEWAY_BASE + "/models", _gateway_key(hermes_home)),
    ]
    for name, url, key in checks:
        try:
            req = urllib.request.Request(
                url, headers={"Authorization": f"Bearer {key}"}, method="GET"
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                out[name] = resp.status == 200
        except Exception:
            out[name] = False
    return out
