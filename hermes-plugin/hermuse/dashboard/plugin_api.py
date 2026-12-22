"""Hermuse dashboard backend, mounted at /api/plugins/hermuse/.

Loaded by the dashboard plugin system (``hermes_cli/web_server_dashboard.py``)
from this file path via ``importlib`` — NOT as part of the plugin package — so
it adds its parent dir to ``sys.path`` to import the sibling ``store``,
``media``, ``avatar`` and ``subscription_bridge`` modules (shared with the
agent plugin), ``dashboard_restart`` and the ``computer`` package. HTTP auth
(the ``/bridge/*``, ``/media/*`` and ``/dashboard/*`` routes included) is
enforced by Hermes' existing ``/api/`` gate; the computer WebSocket (which
that gate does not cover) takes a single-use ticket from
``POST /computer/ticket``, like Hermes' own ``/api/display/ws``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field
from starlette.requests import HTTPConnection

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import avatar  # noqa: E402
import dashboard_restart  # noqa: E402
import feed_images  # noqa: E402
import media  # noqa: E402
import store  # noqa: E402
import subscription_bridge  # noqa: E402
import voice_call  # noqa: E402
from computer import runtime as computer_runtime  # noqa: E402
from computer import setup as computer_setup  # noqa: E402
from computer import state as computer_state  # noqa: E402
from hermes_cli.web_server_chat import _ws_request_is_allowed  # noqa: E402
from hermes_constants import (  # noqa: E402
    get_hermes_home, reset_hermes_home_override, set_hermes_home_override,
)

log = logging.getLogger(__name__)
_initialized_homes = {get_hermes_home().resolve()}


async def _profile_context(connection: HTTPConnection):
    """Scope both HTTP workers and WebSockets without changing process env."""
    profile = connection.query_params.get("profile")
    if profile is None:
        yield
        return
    from hermes_cli.profiles import get_profile_dir, profile_exists

    try:
        home = get_profile_dir(profile).resolve()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid profile") from exc
    if not profile_exists(profile):
        raise HTTPException(status_code=404, detail="profile not found")
    # Leases from a previous dashboard process cannot survive its sockets.
    if home not in _initialized_homes:
        computer_state.reset_control(home)
        _initialized_homes.add(home)
    token = set_hermes_home_override(home)
    try:
        yield
    finally:
        reset_hermes_home_override(token)


router = APIRouter(dependencies=[Depends(_profile_context)])

# Take control leases only live in this process's WebSocket connections, so
# none can survive a dashboard (re)start: the agent holds control again.
try:
    computer_state.reset_control(get_hermes_home())
except OSError as exc:
    log.warning("hermuse computer: could not reset control: %s", exc)

# A bridge set up earlier comes back with the dashboard (server reboot, crash).
subscription_bridge.start_if_configured(get_hermes_home())


def _root() -> Path:
    return store.hermuse_root(get_hermes_home())


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"{what} not found")


# --- Feed ------------------------------------------------------------------


class FeedPostBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    topic: str = Field(default="", max_length=120)
    sources: list[str] = Field(default_factory=list, max_length=20)
    why: str = Field(default="", max_length=1000)
    image_url: Optional[str] = Field(default=None, max_length=2000, pattern=r"^https?://")


class ReactBody(BaseModel):
    reaction: str = Field(pattern="^(love|discuss)$")


@router.get("/feed")
def list_feed(limit: int = Query(default=50, ge=1, le=200)):
    return {"posts": store.list_feed(_root(), limit)}


@router.get("/feed/{post_id}")
def get_feed_post(post_id: str):
    record = store.get_feed_post(_root(), post_id)
    if record is None:
        raise _not_found("feed post")
    return record


@router.post("/feed", status_code=201)
def create_feed_post(payload: FeedPostBody):
    sources = [s for s in (s.strip() for s in payload.sources) if s]
    root = _root()
    record = store.post_feed(
        root,
        title=payload.title.strip(),
        body=payload.body,
        topic=payload.topic.strip(),
        sources=sources,
        why=payload.why.strip(),
        image=feed_images.find_post_image(payload.image_url, sources),
    )
    media.illustrate_feed_post(root, record)  # no image found: one may come later
    return record


@router.get("/feed/{post_id}/image")
def get_feed_image(post_id: str):
    found = store.feed_image(_root(), post_id)
    if found is None:
        raise _not_found("feed image")
    path, mime = found
    return FileResponse(path=str(path), media_type=mime, headers={"Cache-Control": "private, max-age=86400"})


@router.post("/feed/generate")
def generate_feed():
    """Run the feed job now: ``cron.jobs.trigger_job`` marks it due, the
    scheduler (Hermes gateway) fires it on its next tick."""
    cron_jobs, cron_specs = _cron_modules()
    job = cron_specs.find_job(cron_jobs, "feed")
    if job is None:
        raise HTTPException(status_code=409, detail="feed job not registered; enable Hermuse automations first")
    try:
        triggered = cron_jobs.trigger_job(job["id"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if triggered is None:
        raise _not_found("feed job")
    return {"job_id": job["id"], "started": True}


@router.delete("/feed/{post_id}")
def delete_feed_post(post_id: str):
    if not store.delete_feed_post(_root(), post_id):
        raise _not_found("feed post")
    return {"ok": True}


@router.post("/feed/{post_id}/react")
def react_feed_post(post_id: str, payload: ReactBody):
    record = store.react_feed(_root(), post_id, payload.reaction)
    if record is None:
        raise _not_found("feed post")
    return record


# --- Media provider (server-wide) ---------------------------------------------


class MediaConfigBody(BaseModel):
    endpoint: str = Field(max_length=2000)
    token: Optional[str] = Field(default=None, max_length=4000)
    image_model: Optional[str] = Field(default=None, max_length=120)
    video_model: Optional[str] = Field(default=None, max_length=120)
    feed_fallback: Optional[bool] = None


@router.get("/media/config")
def get_media_config():
    return media.load_config().view()


@router.put("/media/config")
def put_media_config(payload: MediaConfigBody):
    changes = payload.model_dump(exclude_unset=True)
    try:
        return media.save_config(**changes).view()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/media/status")
def get_media_status():
    return media.status()


# --- Avatar (per profile) -----------------------------------------------------

_AVATAR_CACHE = {"Cache-Control": "private, no-cache"}  # same URL, new picture after a change
_CANDIDATE_CACHE = {"Cache-Control": "private, max-age=86400"}  # never changes

AvatarState = Literal["idle", "thinking", "replying", "working"]


class AvatarPortraitBody(BaseModel):
    description: str = Field(min_length=1, max_length=avatar.DESCRIPTION_MAX)
    count: int = Field(default=4, ge=1, le=4)


class AvatarSelectBody(BaseModel):
    candidate: int = Field(ge=0, le=3)


class AvatarAnimateBody(BaseModel):
    states: Optional[list[AvatarState]] = Field(default=None, min_length=1, max_length=4)


def _avatar_call(action: Callable[..., Any], *args: Any) -> Any:
    """Avatar refusals as HTTP: busy/unavailable 409, no portrait or bad input 422, unknown 404."""
    try:
        return action(*args)
    except (avatar.AvatarBusy, avatar.AvatarUnavailable) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (avatar.NoPortrait, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/avatar")
def get_avatar():
    return avatar.get_avatar(_root())


@router.delete("/avatar")
def delete_avatar():
    _avatar_call(avatar.clear, _root())
    return {"ok": True}


@router.post("/avatar/portrait", status_code=202)
def start_avatar_portrait(payload: AvatarPortraitBody):
    return _avatar_call(avatar.start_portrait, _root(), payload.description, payload.count)


@router.get("/avatar/portrait")
def get_avatar_portrait():
    path = avatar.portrait_file(_root())
    if path is None:
        raise _not_found("portrait")
    return FileResponse(path=str(path), media_type="image/jpeg", headers=_AVATAR_CACHE)


@router.post("/avatar/select")
def select_avatar_portrait(payload: AvatarSelectBody):
    return _avatar_call(avatar.select, _root(), payload.candidate)


@router.post("/avatar/animate", status_code=202)
def start_avatar_animation(payload: AvatarAnimateBody):
    return _avatar_call(avatar.start_animate, _root(), payload.states)


@router.get("/avatar/jobs/{job_id}")
def get_avatar_job(job_id: str):
    job = avatar.get_job(_root(), job_id)
    if job is None:
        raise _not_found("avatar job")
    return job


@router.get("/avatar/candidates/{job_id}/{n}")
def get_avatar_candidate(job_id: str, n: int):
    path = avatar.candidate_file(_root(), job_id, n)
    if path is None:
        raise _not_found("candidate")
    return FileResponse(path=str(path), media_type="image/jpeg", headers=_CANDIDATE_CACHE)


@router.get("/avatar/states/{state}")
def get_avatar_state(state: str):
    path = avatar.state_file(_root(), state)
    if path is None:
        raise _not_found("animation")
    return FileResponse(path=str(path), media_type="image/webp", headers=_AVATAR_CACHE)


# --- Ideas -----------------------------------------------------------------


class IdeaBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    pitch: str = Field(min_length=1, max_length=8000)
    group: str = Field(min_length=1, max_length=80)
    first_step: str = Field(default="", max_length=2000)
    icon: str = Field(default="", max_length=40)


class IdeaFeedbackBody(BaseModel):
    feedback: str = Field(min_length=1, max_length=4000)


@router.get("/ideas")
def list_ideas(limit: int = Query(default=200, ge=1, le=500)):
    return {"ideas": store.list_ideas(_root(), limit)}


@router.get("/ideas/{idea_id}")
def get_idea(idea_id: str):
    record = store.get_idea(_root(), idea_id)
    if record is None:
        raise _not_found("idea")
    return record


@router.post("/ideas", status_code=201)
def create_idea(payload: IdeaBody):
    try:
        return store.propose_idea(
            _root(),
            title=payload.title.strip(),
            pitch=payload.pitch,
            group=payload.group.strip(),
            first_step=payload.first_step,
            icon=payload.icon.strip(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/ideas/{idea_id}/feedback")
def add_idea_feedback(idea_id: str, payload: IdeaFeedbackBody):
    record = store.feedback_idea(_root(), idea_id, payload.feedback)
    if record is None:
        raise _not_found("idea")
    return record


@router.post("/ideas/{idea_id}/dismiss")
def dismiss_idea(idea_id: str):
    if not store.dismiss_idea(_root(), idea_id):
        raise _not_found("idea")
    return {"ok": True}


# --- Goals -----------------------------------------------------------------


class GoalBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    category: str = Field(pattern="^(health|relationships|finance|career|interests|productivity|something_else)$")
    why: str = Field(min_length=1, max_length=8000)
    target_date: str = Field(default="", max_length=40)
    source: str = Field(default="user", pattern="^(user|agent)$")
    parent_id: Optional[str] = Field(default=None, max_length=64)


class GoalPatchBody(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    done: Optional[bool] = None


class GoalUpdateBody(BaseModel):
    note: str = Field(min_length=1, max_length=8000)
    progress: str = Field(default="", max_length=500)
    status: str = Field(default="", pattern="^(|tracking|done)$")
    status_line: Optional[str] = Field(default=None, max_length=300)


@router.get("/goals")
def list_goals(limit: int = Query(default=200, ge=1, le=500)):
    return {"goals": store.list_goals(_root(), limit)}


@router.get("/goals/{goal_id}")
def get_goal(goal_id: str):
    record = store.get_goal(_root(), goal_id)
    if record is None:
        raise _not_found("goal")
    return record


@router.post("/goals", status_code=201)
def create_goal(payload: GoalBody):
    try:
        return store.track_goal(
            _root(),
            title=payload.title.strip(),
            category=payload.category,
            why=payload.why,
            target_date=payload.target_date.strip(),
            source=payload.source,
            parent_id=(payload.parent_id or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/goals/{goal_id}")
def patch_goal(goal_id: str, payload: GoalPatchBody):
    title = payload.title.strip() if payload.title is not None else None
    if title == "":
        raise HTTPException(status_code=422, detail="title cannot be blank")
    record = store.patch_goal(_root(), goal_id, title=title, done=payload.done)
    if record is None:
        raise _not_found("goal")
    return record


@router.delete("/goals/{goal_id}")
def delete_goal(goal_id: str):
    if not store.delete_goal(_root(), goal_id):
        raise _not_found("goal")
    return {"ok": True}


@router.post("/goals/{goal_id}/update")
def update_goal_route(goal_id: str, payload: GoalUpdateBody):
    record = store.update_goal(
        _root(), goal_id, payload.note, payload.progress, payload.status,
        status_line=payload.status_line,
    )
    if record is None:
        raise _not_found("goal")
    return record


# --- Tasks (Activity) --------------------------------------------------------


@router.get("/tasks")
def list_tasks(
    limit: int = Query(default=100, ge=1, le=store.TASKS_CAP),
    before: Optional[str] = Query(default=None, max_length=64),
):
    cutoff = None
    if before:
        try:
            cutoff = store.parse_iso(before)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="before must be an ISO-8601 timestamp") from exc
    return {"tasks": store.list_tasks(_root(), limit, cutoff)}


# --- Memory (Hermes MEMORY.md / USER.md) -------------------------------------


class MemoryBody(BaseModel):
    entries: list[str] = Field(max_length=1000)


def _memory_lock() -> Optional[Callable[[Path], Any]]:
    """Hermes' own cross-process lock for memory files (``MemoryStore._file_lock``)."""
    try:
        from tools.memory_tool import MemoryStore
    except ImportError:
        return None
    return MemoryStore._file_lock


@router.get("/memory/{target}")
def get_memory(target: str):
    if target not in store.MEMORY_TARGETS:
        raise _not_found("memory target")
    return store.read_memory(get_hermes_home(), target)


@router.put("/memory/{target}")
def put_memory(target: str, payload: MemoryBody):
    if target not in store.MEMORY_TARGETS:
        raise _not_found("memory target")
    try:
        store.write_memory(get_hermes_home(), target, payload.entries, lock=_memory_lock())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True}


# --- Artifacts -------------------------------------------------------------


@router.get("/artifacts")
def list_artifacts(limit: int = Query(default=200, ge=1, le=500)):
    return {"artifacts": store.list_artifacts(_root(), limit)}


@router.get("/artifacts/{artifact_id}")
def get_artifact(artifact_id: str):
    record = store.get_artifact(_root(), artifact_id)
    if record is None:
        raise _not_found("artifact")
    return record


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(artifact_id: str):
    path = store.artifact_file(_root(), artifact_id)
    if path is None:
        raise _not_found("artifact file")
    record = store.get_artifact(_root(), artifact_id) or {}
    return FileResponse(path=str(path), filename=Path(path).name, media_type="application/octet-stream")


# --- Reflections -----------------------------------------------------------


@router.get("/reflections")
def list_reflections(limit: int = Query(default=90, ge=1, le=365)):
    return {"reflections": store.list_reflections(_root(), limit)}


@router.get("/reflections/{day}")
def get_reflection(day: str):
    record = store.get_reflection(_root(), day)
    if record is None:
        raise _not_found("reflection")
    return record


# --- Preferences -----------------------------------------------------------


class MarkdownBody(BaseModel):
    content: str = Field(max_length=100000)


@router.get("/preferences")
def get_preferences():
    return {"name": store.PREFERENCES_FILE, "content": store.read_managed(_root(), store.PREFERENCES_FILE)}


@router.put("/preferences")
def put_preferences(payload: MarkdownBody):
    store.write_managed(_root(), store.PREFERENCES_FILE, payload.content)
    return {"ok": True, "name": store.PREFERENCES_FILE}


# --- Managed files (allow-listed) ------------------------------------------


@router.get("/files")
def list_managed_files():
    return {"files": list(store.MANAGED_FILES)}


@router.get("/files/{name}")
def get_managed_file(name: str):
    # Exact allow-list match — no path joining of user input, so traversal
    # ("../", absolute paths, unknown names) can never resolve to a file.
    if name not in store.MANAGED_FILES:
        raise _not_found("file")
    return {"name": name, "content": store.read_managed(_root(), name)}


@router.put("/files/{name}")
def put_managed_file(name: str, payload: MarkdownBody):
    if name not in store.MANAGED_FILES:
        raise _not_found("file")
    store.write_managed(_root(), name, payload.content)
    return {"ok": True, "name": name}


# --- Cron ------------------------------------------------------------------


def _cron_modules() -> tuple[Any, Any]:
    try:
        from cron import jobs as cron_jobs
        import cron_specs  # noqa: E402 — plugin-root import, see sys.path above
    except ImportError as exc:
        raise HTTPException(status_code=500, detail=f"cron backend unavailable: {exc}") from exc
    return cron_jobs, cron_specs


@router.get("/cron")
def cron_status():
    cron_jobs, cron_specs = _cron_modules()
    out: list[dict[str, Any]] = []
    for spec in cron_specs.SPECS:
        job = cron_specs.find_job(cron_jobs, spec.key)
        out.append({
            "key": spec.key,
            "name": spec.name,
            "schedule": spec.schedule,
            "hidden": spec.hidden,
            "registered": job is not None,
            "job_id": job.get("id") if job else None,
            "enabled": bool(job.get("enabled", True)) if job else False,
            "next_run_at": job.get("next_run_at") if job else None,
        })
    return {"jobs": out}


@router.post("/cron/enable")
def cron_enable():
    cron_jobs, cron_specs = _cron_modules()
    results = cron_specs.register_all(cron_jobs)
    return {
        "jobs": [
            {"key": key, "job_id": record.get("id"), "created": created,
             "next_run_at": record.get("next_run_at")}
            for key, (record, created) in results.items()
        ]
    }


@router.post("/cron/disable")
def cron_disable():
    cron_jobs, cron_specs = _cron_modules()
    return {"removed": cron_specs.remove_all(cron_jobs)}


# --- Dashboard ---------------------------------------------------------------


@router.get("/dashboard")
def dashboard_status():
    """This start of the dashboard process: ``boot`` changes once it restarted."""
    return {"boot": dashboard_restart.BOOT}


@router.post("/dashboard/restart", status_code=202)
def restart_dashboard():
    """Restarts this dashboard in place once the answer is out (see ``dashboard_restart``)."""
    try:
        argv = dashboard_restart.command_line()
    except dashboard_restart.RestartUnavailable as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    if not dashboard_restart.schedule(argv):
        raise HTTPException(status_code=409, detail="The dashboard is already restarting.")
    return {"boot": dashboard_restart.BOOT}


# --- Subscription bridge ---------------------------------------------------


class BridgeLoginBody(BaseModel):
    provider: str = Field(min_length=1, max_length=40)


class BridgeCallbackBody(BaseModel):
    redirect_url: str = Field(min_length=1, max_length=subscription_bridge.MAX_REDIRECT_URL_CHARS)


class BridgeStateBody(BaseModel):
    state: str = Field(min_length=1, max_length=200)


def _bridge_call(action: Callable[..., Any], *args: Any) -> Any:
    """Bridge failures as HTTP: bad input 400, unavailable here/now 409, broken 502."""
    try:
        return action(get_hermes_home(), *args)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except subscription_bridge.BridgeUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except subscription_bridge.BridgeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/bridge/status")
def bridge_status():
    return subscription_bridge.status(get_hermes_home())


@router.post("/bridge/ensure")
def bridge_ensure():
    return _bridge_call(subscription_bridge.ensure)


@router.post("/bridge/login")
def bridge_start_login(payload: BridgeLoginBody):
    return _bridge_call(subscription_bridge.start_login, payload.provider)


@router.get("/bridge/login/status")
def bridge_login_status(state: str = Query(min_length=1, max_length=200)):
    return _bridge_call(subscription_bridge.login_status, state)


@router.post("/bridge/login/callback")
def bridge_login_callback(payload: BridgeCallbackBody):
    return _bridge_call(subscription_bridge.submit_callback, payload.redirect_url)


@router.post("/bridge/login/cancel")
def bridge_cancel_login(payload: BridgeStateBody):
    return _bridge_call(subscription_bridge.cancel_login, payload.state)


# ``:path`` so a name with "/" (``..%2Fx.json``) reaches the validation (400)
# instead of missing the route.
@router.delete("/bridge/accounts/{name:path}")
def bridge_delete_account(name: str):
    if not _bridge_call(subscription_bridge.delete_account, name):
        raise _not_found("account")
    return {"ok": True, "name": name}


@router.get("/bridge/models")
def bridge_models():
    return _bridge_call(subscription_bridge.models)


# --- Computer --------------------------------------------------------------

_COMPUTER_TICKET_PROVIDER = "hermuse-computer"
_CLOSE_UNAVAILABLE = 4001
_CLOSE_BAD_TICKET = 4401
_CLOSE_NOT_ALLOWED = 4403
_STATE_PERIOD_S = 2.0
_UPSTREAM_ATTEMPTS = 10  # screend may still be starting right after ensure_running
_UPSTREAM_RETRY_S = 0.5
_UPSTREAM_MAX_MESSAGE = 16 * 1024 * 1024
_FPS_DEFAULT, _FPS_MIN, _FPS_MAX = 5, 1, 10
_INPUT_TYPES = frozenset({"move", "down", "up", "wheel", "key", "text"})
_TAB_ACTIONS = frozenset({"activate", "close"})


def _computer_mode(home: Path) -> str:
    mode = (computer_state.read_runtime(home) or {}).get("mode")
    return mode if mode in computer_runtime.MODES else "browser"


def _computer_status(home: Path) -> dict[str, Any]:
    status = computer_runtime.get_runtime().status(home)
    return {**status, "control": computer_state.read_control(home)["holder"],
            "mode": _computer_mode(home)}


@router.get("/computer/status")
def computer_status():
    return _computer_status(get_hermes_home())


@router.post("/computer/setup")
def computer_setup_route():
    return computer_setup.setup(get_hermes_home())


@router.post("/computer/start")
def computer_start():
    home = get_hermes_home()
    try:
        computer_runtime.get_runtime().ensure_running(home)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _computer_status(home)


@router.post("/computer/stop")
def computer_stop():
    home = get_hermes_home()
    try:
        computer_runtime.get_runtime().stop(home)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _computer_status(home)


@router.get("/computer/thumbnail")
def computer_thumbnail():
    rt = computer_state.read_runtime(get_hermes_home())
    try:
        if rt is None:
            raise RuntimeError("no runtime.json")
        jpeg = computer_runtime.get_runtime().thumbnail(rt)
    except Exception as exc:  # noqa: BLE001 — unreachable screend = not running
        raise HTTPException(status_code=409, detail="computer is not running") from exc
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# ``:path`` so an id with "/" (``..%2Fx``) reaches the validation (400) instead
# of missing the route.
@router.get("/computer/snapshots/{tool_call_id:path}")
def computer_snapshot(tool_call_id: str):
    path = computer_state.snapshot_path(get_hermes_home(), tool_call_id)
    if path is None:
        raise HTTPException(status_code=400, detail="invalid tool call id")
    try:
        jpeg = path.read_bytes()
    except FileNotFoundError:
        raise _not_found("snapshot") from None
    return Response(content=jpeg, media_type="image/jpeg")


@router.post("/computer/ticket")
def computer_ticket():
    from hermes_cli.dashboard_auth.ws_tickets import mint_ticket

    identity = {"user_id": str(get_hermes_home().resolve()),
                "provider": _COMPUTER_TICKET_PROVIDER}
    # Hermes 1.0 gates plugin WebSockets on a plugin-scoped ticket presented
    # in the `hermes-plugin-ticket.` subprotocol. Mint one of those when the
    # running Hermes offers it (the computer client dials with the
    # subprotocol); older Hermes keeps the plain ?ticket= this plugin checks.
    try:
        from hermes_cli.web_routers.webapp import mint_socket_ticket
        from hermes_cli.web_session_sockets import PLUGIN_SOCKET
        return {"ticket": mint_socket_ticket(identity, PLUGIN_SOCKET,
                                             plugin="hermuse")}
    except Exception:
        return {"ticket": mint_ticket(user_id=identity["user_id"],
                                      provider=_COMPUTER_TICKET_PROVIDER)}


def _consume_computer_ticket(ticket: str) -> bool:
    from hermes_cli.dashboard_auth.ws_tickets import TicketInvalid, consume_ticket

    if not ticket:
        return False
    try:
        info = consume_ticket(ticket)
    except TicketInvalid:
        return False
    return (info.get("provider") == _COMPUTER_TICKET_PROVIDER
            and info.get("user_id") == str(get_hermes_home().resolve()))


def _fps(raw: Optional[str]) -> int:
    try:
        fps = int(raw or _FPS_DEFAULT)
    except ValueError:
        fps = _FPS_DEFAULT
    return min(max(fps, _FPS_MIN), _FPS_MAX)


def _close_reason(text: str) -> str:
    return text.encode("utf-8")[:120].decode("utf-8", "ignore")  # a close frame holds <= 123 bytes


def _computer_ws_admitted(ws) -> bool:
    """True once Hermes' plugin WebSocket gate redeemed the subprotocol
    ticket for this socket, or when this plugin's own ?ticket= is valid."""
    try:
        from hermes_cli.web_session_sockets import (
            authenticate_plugin_ws, gate_admitted_plugin_ws)
        if (authenticate_plugin_ws(ws) is not None
                or gate_admitted_plugin_ws(ws) is not None):
            return True
    except Exception:
        pass
    return _consume_computer_ticket(ws.query_params.get("ticket", ""))


@router.websocket("/computer/ws")
async def computer_ws(ws: WebSocket) -> None:
    # Order of Hermes' /api/display/ws: Host/Origin/peer policy before accept;
    # ticket and computer state after it, so code + reason reach the client.
    if not _ws_request_is_allowed(ws):
        await ws.close(code=_CLOSE_NOT_ALLOWED)
        return
    await ws.accept()
    if not _computer_ws_admitted(ws):
        await ws.close(code=_CLOSE_BAD_TICKET, reason="ticket missing, expired or used")
        return
    home = get_hermes_home()
    backend = computer_runtime.get_runtime()
    try:
        rt = await asyncio.to_thread(backend.ensure_running, home)
    except Exception as exc:  # noqa: BLE001 — any failure: the computer cannot start
        await ws.close(code=_CLOSE_UNAVAILABLE, reason=_close_reason(str(exc)))
        return
    await _ComputerViewer(ws, home, backend, rt).run(_fps(ws.query_params.get("fps")))


_viewers: set["_ComputerViewer"] = set()  # /computer/ws connections of this process


async def _broadcast_state() -> None:
    live = [viewer for viewer in _viewers if not viewer.closing]
    await asyncio.gather(*(viewer.push_state(force=True) for viewer in live),
                         return_exceptions=True)


class _ComputerViewer:
    """One ``/computer/ws`` connection bridged to screend's ``/stream``.

    Frames and geometry pass through untouched; ``state`` messages add control,
    mode and tabs. Input reaches the computer only from the viewer whose lease
    is the stored one; disconnecting releases this viewer's lease (a no-op when
    another viewer took over since).
    """

    def __init__(self, ws: WebSocket, home: Path, backend: Any, rt: dict[str, Any]) -> None:
        self.ws = ws
        self.home = home
        self.backend = backend
        self.rt = rt
        self.lease_id: Optional[str] = None
        self.sent_state: Optional[dict[str, Any]] = None
        self.closing = False
        self.send_lock = asyncio.Lock()
        self.state_lock = asyncio.Lock()

    async def _send(self, *, text: Optional[str] = None, data: Optional[bytes] = None) -> None:
        async with self.send_lock:
            if text is not None:
                await self.ws.send_text(text)
            else:
                await self.ws.send_bytes(data or b"")

    def _state(self) -> dict[str, Any]:
        """Blocking (control/runtime files + CDP tab list): run in a thread."""
        control = computer_state.read_control(self.home)
        try:
            pages = self.backend.tabs(self.rt)
        except Exception:  # noqa: BLE001 — Chromium restarting: no tabs for now
            pages = []
        return {
            "t": "state",
            "control": control["holder"],
            "mine": self.lease_id is not None and self.lease_id == control["lease_id"],
            "mode": _computer_mode(self.home),
            # /json/list is most-recently-used first: the first page is in front.
            "tabs": [{**page, "active": index == 0} for index, page in enumerate(pages)],
        }

    async def push_state(self, force: bool = False) -> None:
        async with self.state_lock:
            payload = await asyncio.to_thread(self._state)
            if force or payload != self.sent_state:
                self.sent_state = payload
                await self._send(text=json.dumps(payload))

    def _in_control(self) -> bool:
        return (self.lease_id is not None
                and self.lease_id == computer_state.read_control(self.home)["lease_id"])

    async def run(self, fps: int) -> None:
        upstream = await self._connect(fps)
        if upstream is None:
            await self.ws.close(code=_CLOSE_UNAVAILABLE, reason="the computer screen is not answering")
            return
        _viewers.add(self)
        pumps = [asyncio.create_task(self._from_upstream(upstream)),
                 asyncio.create_task(self._from_viewer(upstream)),
                 asyncio.create_task(self._state_loop())]
        upstream_ended = False
        try:
            done, pending = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            upstream_ended = pumps[0] in done
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                if task.exception() is not None:
                    log.debug("hermuse computer ws ended: %r", task.exception())
        finally:
            self.closing = True
            try:
                await upstream.close()
                if self.lease_id is not None:
                    released = await asyncio.to_thread(
                        computer_state.release_control, self.home, self.lease_id)
                    self.lease_id = None
                    if released:
                        await _broadcast_state()
            finally:
                _viewers.discard(self)  # last: a viewer is gone once its lease is settled
        try:
            if upstream_ended:
                await self.ws.close(code=_CLOSE_UNAVAILABLE, reason="the computer screen stream ended")
            else:
                await self.ws.close()
        except Exception:  # noqa: BLE001 — the viewer already went away
            pass

    async def _connect(self, fps: int) -> Any:
        from websockets.asyncio.client import connect

        token = urllib.parse.quote(str(self.rt["token"]), safe="")
        url = f"ws://127.0.0.1:{int(self.rt['screen_port'])}/stream?token={token}&fps={fps}"
        error: Optional[Exception] = None
        for _ in range(_UPSTREAM_ATTEMPTS):
            try:
                return await connect(url, max_size=_UPSTREAM_MAX_MESSAGE, compression=None,
                                     proxy=None, open_timeout=5)
            except Exception as exc:  # noqa: BLE001 — refused/handshake/timeout: retry
                error = exc
                await asyncio.sleep(_UPSTREAM_RETRY_S)
        log.warning("hermuse computer: screen stream unreachable: %s", error)
        return None

    async def _from_upstream(self, upstream: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            async for message in upstream:
                if isinstance(message, bytes):
                    await self._send(data=message)
                else:
                    await self._send(text=message)
        except ConnectionClosed:
            pass

    async def _from_viewer(self, upstream: Any) -> None:
        from websockets.exceptions import ConnectionClosed

        while True:
            message = await self.ws.receive()
            if message.get("type") == "websocket.disconnect":
                return
            text = message.get("text")
            if text is None:
                continue
            try:
                data = json.loads(text)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            try:
                await self._handle(data, text, upstream)
            except ConnectionClosed:
                return

    async def _handle(self, message: dict[str, Any], raw: str, upstream: Any) -> None:
        kind = message.get("t")
        if kind in _INPUT_TYPES:
            if self._in_control():
                await upstream.send(raw)
        elif kind == "take":
            self.lease_id = await asyncio.to_thread(computer_state.take_control, self.home)
            await _broadcast_state()
        elif kind == "release":
            await asyncio.to_thread(computer_state.release_control, self.home, self.lease_id)
            self.lease_id = None
            await _broadcast_state()
        elif kind == "mode":
            mode = message.get("mode")
            if mode in computer_runtime.MODES:
                await self._backend_call(self.backend.set_mode, mode)
        elif kind == "tab":
            action, tab_id = message.get("action"), message.get("id")
            if action in _TAB_ACTIONS and isinstance(tab_id, str) and tab_id:
                call = self.backend.activate if action == "activate" else self.backend.close_tab
                await self._backend_call(call, tab_id)

    async def _backend_call(self, call: Any, argument: str) -> None:
        try:
            await asyncio.to_thread(call, self.rt, argument)
        except Exception as exc:  # noqa: BLE001 — report in logs, keep the stream
            log.warning("hermuse computer: %s(%s) failed: %s", call.__name__, argument, exc)
            return
        await _broadcast_state()

    async def _state_loop(self) -> None:
        while True:
            await self.push_state()
            await asyncio.sleep(_STATE_PERIOD_S)


# --- Voice call -------------------------------------------------------------
# Hermuse voice call (added 2026-12-22): the call page plus the three
# pipeline routes live in the sibling ``voice_call`` module (local
# faster-whisper STT -> Hermes gateway API -> local Irodori-TTS).
# Telegram Bot API has no voice-call primitive, so the call lives here
# in the Hermuse surface instead.


class VoiceSpeakBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class VoiceTurnBody(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    history: list[dict[str, Any]] = Field(default_factory=list, max_length=40)


@router.get("/voice/status")
def voice_status_route():
    return voice_call.status(get_hermes_home())


@router.get("/voice/call")
def voice_call_page():
    page = Path(__file__).resolve().parent / "voice_call.html"
    if not page.is_file():
        raise _not_found("voice call page")
    return HTMLResponse(page.read_text(encoding="utf-8"))


@router.post("/voice/transcribe")
async def voice_transcribe_route(request: Request):
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty audio body")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="audio too large")
    mime = (request.headers.get("content-type") or "").split(";")[0].strip()
    ext = voice_call._EXT_BY_MIME.get(mime, "webm")
    try:
        transcript = voice_call.transcribe_bytes(
            data, f"voice.{ext}", mime or "audio/webm"
        )
    except Exception:
        log.exception("hermuse voice: transcription failed")
        raise HTTPException(
            status_code=502, detail="transcription failed (local STT server)"
        )
    return {"ok": True, "transcript": transcript}


@router.post("/voice/speak")
def voice_speak_route(payload: VoiceSpeakBody):
    try:
        audio = voice_call.speak_bytes(payload.text)
    except Exception:
        log.exception("hermuse voice: TTS failed")
        raise HTTPException(status_code=502, detail="TTS failed (local Irodori server)")
    return Response(
        content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"}
    )


@router.post("/voice/turn")
def voice_turn_route(payload: VoiceTurnBody):
    try:
        reply = voice_call.turn_reply(get_hermes_home(), payload.history, payload.text)
    except Exception:
        log.exception("hermuse voice: gateway turn failed")
        raise HTTPException(
            status_code=502, detail="Hermes reply failed (gateway API server)"
        )
    return {"ok": True, "reply": reply}


# --- Tools: phone / real browser / Hermuse Network (2026-12-22) ------------

class PhoneCallBody(BaseModel):
    number: str = Field(min_length=3, max_length=24)


class PhoneSmsBody(BaseModel):
    number: str = Field(min_length=3, max_length=24)
    text: str = Field(min_length=1, max_length=1000)


def _run_command(argv: list[str], *, env_extra: dict[str, str] | None = None,
                 timeout: int = 150) -> dict[str, Any]:
    import os as _os
    import subprocess
    env = dict(_os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)
        return {"ok": r.returncode == 0, "output": ((r.stdout or "") + (r.stderr or ""))[-2000:]}
    except Exception as exc:  # noqa: BLE001 - report, never raise to the model
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}"}


def _phone_ctl() -> Path:
    return Path.home() / ".hermes" / "skills" / "phone-call-sms" / "scripts" / "phone_ctl.py"


@router.post("/tools/phone/call")
def tools_phone_call(payload: PhoneCallBody):
    return _run_command(
        [sys.executable, str(_phone_ctl()), "call", payload.number.strip(), "--confirm"],
        env_extra={"HERMES_PHONE_ALLOW_CALL": "1"},
    )


@router.post("/tools/phone/sms")
def tools_phone_sms(payload: PhoneSmsBody):
    return _run_command(
        [sys.executable, str(_phone_ctl()), "sms-send", payload.number.strip(), payload.text, "--confirm"],
        env_extra={"HERMES_PHONE_ALLOW_SMS": "1"},
    )


@router.post("/tools/realbrowser/{action}")
def tools_realbrowser(action: str):
    if action not in ("start", "stop"):
        raise HTTPException(status_code=400, detail="action must be start or stop")
    script = Path.home() / ".hermes" / "real-browser" / ("launch.sh" if action == "start" else "stop.sh")
    if not script.is_file():
        raise HTTPException(status_code=404, detail="real-browser scripts not found")
    return _run_command(["bash", str(script)], timeout=90)


def _network_path(home: Path) -> Path:
    return store.hermuse_root(home) / "network.json"


def _network_load(home: Path) -> dict[str, Any]:
    try:
        data = json.loads(_network_path(home).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _network_save(home: Path, data: dict[str, Any]) -> None:
    p = _network_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


@router.get("/tools/network")
def tools_network_status():
    home = get_hermes_home()
    data = _network_load(home)
    return {"ok": True, "invite": data.get("invite"), "peers": data.get("peers", [])}


class NetworkInviteBody(BaseModel):
    label: str = Field(default="", max_length=60)


class NetworkAcceptBody(BaseModel):
    code: str = Field(min_length=4, max_length=24)
    label: str = Field(default="", max_length=60)


@router.post("/tools/network/invite")
def tools_network_invite(payload: NetworkInviteBody | None = None):
    import secrets
    from datetime import datetime, timezone
    home = get_hermes_home()
    data = _network_load(home)
    code = "-".join((secrets.token_hex(2).upper(), secrets.token_hex(2).upper()))
    data["invite"] = {
        "code": code,
        "label": (payload.label if payload else "").strip(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _network_save(home, data)
    return {"ok": True, "invite": data["invite"]}


@router.post("/tools/network/accept")
def tools_network_accept(payload: NetworkAcceptBody):
    from datetime import datetime, timezone
    home = get_hermes_home()
    data = _network_load(home)
    peers = [p for p in data.get("peers", []) if isinstance(p, dict) and p.get("code") != payload.code]
    peers.append({
        "code": payload.code.upper(),
        "label": payload.label.strip(),
        "connected_at": datetime.now(timezone.utc).isoformat(),
    })
    data["peers"] = peers
    _network_save(home, data)
    return {"ok": True, "peers": peers}


@router.post("/tools/network/remove")
def tools_network_remove(payload: NetworkAcceptBody):
    home = get_hermes_home()
    data = _network_load(home)
    data["peers"] = [p for p in data.get("peers", []) if isinstance(p, dict) and p.get("code") != payload.code.upper()]
    _network_save(home, data)
    return {"ok": True, "peers": data["peers"]}


class MediaGenBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)


@router.post("/tools/media/image")
def tools_media_image(payload: MediaGenBody):
    import base64
    try:
        out = media.Client(media.load_config()).generate_images(
            payload.prompt.strip(), count=1, aspect_ratio="16:9"
        )
        _, data, ext = out[0]
        mime = {"png": "image/png", "webp": "image/webp", "jpg": "image/jpeg",
                "jpeg": "image/jpeg"}.get(ext.lower(), "image/png")
        # Trust the bytes' magic over the provider's extension.
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            mime = "image/webp"
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            mime = "image/png"
        elif data[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        return {"ok": True, "mime": mime, "data": base64.b64encode(data).decode("ascii")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:500]}


@router.post("/tools/media/video")
def tools_media_video(payload: MediaGenBody):
    import base64
    try:
        data = media.Client(media.load_config()).generate_video(payload.prompt.strip(), "")
        return {"ok": True, "mime": "video/mp4", "data": base64.b64encode(data).decode("ascii")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:500]}


@router.get("/tools/connectors")
def tools_connectors():
    import shutil
    import subprocess
    exe = shutil.which("hermes") or str(Path.home() / ".local" / "bin" / "hermes")
    try:
        r = subprocess.run([exe, "connectors", "accounts"], capture_output=True, text=True, timeout=60)
        return {"ok": r.returncode == 0, "output": ((r.stdout or "") + (r.stderr or ""))[-4000:]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}"}


@router.post("/tools/ideas/propose")
def tools_ideas_propose():
    import shutil
    import subprocess
    jobs_path = Path.home() / ".hermes" / "cron" / "jobs.json"
    try:
        jobs = json.loads(jobs_path.read_text(encoding="utf-8")).get("jobs", [])
        job = next((j for j in jobs if "Hermuse ideas" in str(j.get("name", ""))), None)
    except (OSError, ValueError) as exc:
        return {"ok": False, "output": f"cannot read jobs.json: {exc}"}
    if not job:
        return {"ok": False, "output": "Hermuse ideas job not found"}
    exe = shutil.which("hermes") or str(Path.home() / ".local" / "bin" / "hermes")
    try:
        # `hermes cron run` may take longer than an HTTP request; fire and forget.
        subprocess.Popen([exe, "cron", "run", str(job.get("id"))],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return {"ok": True, "job_id": job.get("id"), "output": "triggered"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}"}


_CONNECTOR_JOBS: dict[str, dict[str, Any]] = {}


class ConnectorConnectBody(BaseModel):
    app: str = Field(min_length=1, max_length=40)
    alias: str = Field(default="", max_length=40)


@router.post("/tools/connectors/connect")
def tools_connectors_connect(payload: ConnectorConnectBody):
    import shutil
    import subprocess
    import threading
    import time
    import uuid
    exe = shutil.which("hermes") or str(Path.home() / ".local" / "bin" / "hermes")
    argv = [exe, "connectors", "connect", payload.app.strip().lower()]
    alias = payload.alias.strip()
    if alias:
        argv += ["--alias", alias]
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1, start_new_session=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}"}
    job: dict[str, Any] = {"id": uuid.uuid4().hex[:8], "state": "starting",
                           "url": None, "output": []}
    _CONNECTOR_JOBS[job["id"]] = job

    def _pump() -> None:
        try:
            for raw in proc.stdout:  # type: ignore[union-attr]
                line = str(raw).rstrip("\n")
                job["output"].append(line)
                job["output"] = job["output"][-40:]
                if line.startswith("http") and job["url"] is None:
                    job["url"] = line.strip()
                job["state"] = "awaiting" if job["url"] else "starting"
            proc.wait()
            job["state"] = "connected" if proc.returncode == 0 else "failed"
        except Exception as exc:  # noqa: BLE001
            job["state"] = f"error: {exc}"

    threading.Thread(target=_pump, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline and job["url"] is None and job["state"] == "starting":
        time.sleep(0.2)
    return {"ok": True, "job": job["id"], "state": job["state"], "url": job["url"],
            "output": "\n".join(job["output"])[-800:]}


@router.get("/tools/connectors/jobs/{job_id}")
def tools_connectors_job(job_id: str):
    job = _CONNECTOR_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="unknown connector job")
    return {"ok": True, "job": job_id, "state": job["state"], "url": job["url"],
            "output": "\n".join(job["output"])[-800:]}


@router.get("/tools/connectors/list")
def tools_connectors_list():
    import shutil
    import subprocess
    exe = shutil.which("hermes") or str(Path.home() / ".local" / "bin" / "hermes")
    try:
        r = subprocess.run([exe, "connectors", "list"], capture_output=True, text=True, timeout=60)
        return {"ok": r.returncode == 0, "output": ((r.stdout or "") + (r.stderr or ""))[-4000:]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "output": f"{type(exc).__name__}: {exc}"}


_CONNECTOR_JA: dict[str, str] = {
    'Create, read, and edit presentations': 'プレゼンテーションを作成、閲覧、編集する',
    'Create, send, and track documents': 'ドキュメントの作成、送信、追跡',
    'Find contacts and manage outreach': '連絡先を見つけてアウトリーチを管理する',
    'Find, create, and edit designs': 'デザインの検索、作成、編集',
    'Find, read, and manage files and folders': 'ファイルとフォルダーの検索、読み取り、管理',
    'Find, read, and organise files': 'ファイルの検索、読み取り、整理',
    'Investigate issues, events, and releases': '問題、イベント、リリースを調査する',
    'Investigate metrics, logs, incidents, and dashboards': 'メトリクス、ログ、インシデント、ダッシュボードを調査する',
    'Investigate monitors, incidents, and logs': 'モニター、インシデント、ログを調査する',
    'Look up people and company records': '人物や会社の記録を検索する',
    'Manage Postgres projects and branches, and run SQL': 'Postgres プロジェクトとブランチを管理し、SQL を実行する',
    'Manage SQLite databases and groups': 'SQLite データベースとグループを管理する',
    'Manage people, campaigns, and broadcasts': '人材、キャンペーン、ブロードキャストを管理する',
    'Manage products, orders, and customers': '製品、注文、顧客を管理する',
    'Manage projects and deployments, and read logs': 'プロジェクトとデプロイメントを管理し、ログを読み取る',
    'Manage projects, databases, and functions': 'プロジェクト、データベース、機能を管理する',
    'Manage projects, services, and deployments': 'プロジェクト、サービス、展開を管理する',
    'Manage zones, DNS, Workers, and storage': 'ゾーン、DNS、ワーカー、ストレージを管理する',
    'Post and moderate in a server as a bot': 'ボットとしてサーバーに投稿およびモデレートする',
    'Query ClickHouse Cloud data': 'ClickHouse Cloud データのクエリ',
    'Query product analytics and feature flags': '製品分析と機能フラグのクエリ',
    'Read and answer customer support threads': 'カスタマー サポート スレッドを読んで回答する',
    'Read and edit bases, tables, and records': 'ベース、テーブル、レコードの読み取りと編集',
    'Read and edit spreadsheets': 'スプレッドシートの読み取りと編集',
    'Read and manage candidates, jobs, and interviews': '候補者、求人、面接を読んで管理する',
    'Read and manage customers, products, and payments': '顧客、製品、支払いの読み取りと管理',
    'Read and manage tasks and projects': 'タスクとプロジェクトの読み取りと管理',
    'Read and manage to-do lists': 'To Do リストを読んで管理する',
    'Read and post messages, and search channels': 'メッセージの読み取りと投稿、およびチャネルの検索',
    'Read bookings and manage scheduling links': '予約の読み取りとスケジュールリンクの管理',
    'Read conversations, contacts, and help articles': '会話、連絡先、ヘルプ記事を読む',
    'Read your schedule and create or change events': 'スケジュールを読んでイベントを作成または変更する',
    'Read, search, draft, and send email': '電子メールの読み取り、検索、下書き、送信',
    'Read, write, and edit documents': 'ドキュメントの読み取り、書き込み、編集',
    'Research keywords, domains, and competitors': 'キーワード、ドメイン、競合他社を調査する',
    'Run questions and read dashboards': '質問を実行し、ダッシュボードを読む',
    'Search and read product documentation': '製品ドキュメントを検索して読む',
    'Search meeting notes and transcripts': '会議のメモと記録を検索する',
    'Search, create, and update issues': '問題の検索、作成、更新',
    'Search, create, and update issues and projects': '課題とプロジェクトを検索、作成、更新する',
    'Search, read, and edit pages and databases': 'ページとデータベースの検索、読み取り、編集',
    'Search, read, and write wiki pages': 'Wiki ページの検索、読み取り、書き込み',
    'Send and manage transactional email': 'トランザクション電子メールの送信と管理',
    'Send email and manage lists and templates': '電子メールを送信し、リストとテンプレートを管理する',
    'Use Adobe Marketing Agent through Hermes': 'Hermes を通じて Adob\u200b\u200be Marketing Agent を使用する',
    'Use Ahrefs through Hermes': 'Hermesを通じて Ahrefs を使用する',
    'Use Amplitude through Hermes': 'Hermesを通じて振幅を使用する',
    'Use Cashfree Payments through Hermes': 'Hermesを通じてキャッシュフリー決済を利用する',
    'Use Circleback through Hermes': 'Hermes経由でサークルバックを利用する',
    'Use Clickup through Hermes': 'Hermesを通じてクリックアップを使用する',
    'Use Coinbase Agents through Hermes': 'Hermesを通じて Coinbase エージェントを使用する',
    'Use Coinbase Wallet through Hermes': 'Hermesを通じて Coinbase ウォレットを使用する',
    'Use Greptile through Hermes': 'Hermesを通じてグレプタイルを使用する',
    'Use Higgsfield through Hermes': 'Hermesを通じてヒッグスフィールドを使用する',
    'Use Memelord through Hermes': 'Hermes経由でミームロードを使用する',
    'Use Plaid through Hermes': 'Hermesを通じてチェック柄を使用',
    'Use Pylon through Hermes': 'Hermesを通してパイロンを使用する',
    'Use Ramp through Hermes': 'Hermes経由でランプを使用する',
    'Use Statsig through Hermes': 'Hermes を通じて Statsig を使用する',
    'Use Todoist through Hermes': 'Hermes 経由で Todoist を使用する',
    'Use Wispr Flow through Hermes': 'Hermesを通じて Wispr フローを使用する',
    'Commerce': '商業',
    'Communication': 'コミュニケーション',
    'Data and monitoring': 'データとモニタリング',
    'Design and media': 'デザインとメディア',
    'Developer': '開発者',
    'Files and docs': 'ファイルとドキュメント',
    'Sales and support': '販売とサポート',
    'Work management': '作業管理',
}

_CONNECTOR_CATALOG_CACHE: dict[str, Any] = {"at": 0.0, "apps": []}


@router.get("/tools/connectors/catalog")
def tools_connectors_catalog():
    import time as _time
    from tools.connectors.portal.client import PortalConnectorClient
    now = _time.time()
    if _CONNECTOR_CATALOG_CACHE["apps"] and now - float(_CONNECTOR_CATALOG_CACHE["at"]) < 600.0:
        return {"ok": True, "apps": _CONNECTOR_CATALOG_CACHE["apps"]}
    entries = []
    try:
        cat = PortalConnectorClient().public_catalog()
        entries = list(cat.model_dump(by_alias=True).get("connectors") or [])
    except Exception:  # noqa: BLE001 - fall back to connected flags below
        entries = []
    flags: dict[str, bool] = {}
    try:
        from tools.connectors.managed import managed_client
        for r in managed_client(creates_guest=True).list_connectors():
            flags[str(r.get("connector", ""))] = bool(r.get("connected"))
    except Exception:  # noqa: BLE001
        pass
    accounts: dict[str, list[dict[str, Any]]] = {}
    try:
        for a in PortalConnectorClient().list_accounts():
            accounts.setdefault(str(a.get("connector", "")), []).append({
                "id": a.get("connectionId") or a.get("connection_id"),
                "label": a.get("label") or a.get("name") or "",
                "alias": a.get("alias"),
                "status": a.get("status"),
                "disabled": bool(a.get("disabled")),
            })
    except Exception:  # noqa: BLE001
        pass
    apps = []
    seen = set()
    for e in entries:
        slug = str(e.get("slug") or e.get("connector") or "")
        if not slug:
            continue
        seen.add(slug)
        acc = accounts.get(slug, [])
        desc_en = str(e.get("description") or "")
        cat_en = str(e.get("category") or "")
        apps.append({
            "slug": slug,
            "name": str(e.get("name") or slug),
            "description": desc_en,
            "description_ja": _CONNECTOR_JA.get(desc_en, ""),
            "category": cat_en,
            "category_ja": _CONNECTOR_JA.get(cat_en, ""),
            "logoUrl": e.get("logoUrl") or e.get("logo_url"),
            "connected": bool(flags.get(slug)) or any(not a["disabled"] for a in acc),
            "accounts": acc,
        })
    for slug, acc in accounts.items():
        if slug in seen:
            continue
        apps.append({"slug": slug, "name": slug, "description": "", "category": "",
                     "logoUrl": None, "connected": any(not a["disabled"] for a in acc),
                     "accounts": acc})
    apps.sort(key=lambda a: (not a["connected"], a["name"].lower()))
    _CONNECTOR_CATALOG_CACHE["at"] = now
    _CONNECTOR_CATALOG_CACHE["apps"] = apps
    return {"ok": True, "apps": apps}
