"""Slack Socket Mode Lifecycle Worker (Optional `slack-bolt`, Zero ngrok).

Automatically activates real Slack Socket Mode when BOTH `SLACK_BOT_TOKEN` (`xoxb-...`)
and `SLACK_APP_TOKEN` (`xapp-...`) are configured in `.env` and `slack-bolt` is installed.
Otherwise runs cleanly in zero-token Dry-Run Simulator mode with full outbound Block Kit recording.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import threading
from typing import Any

from backend.core.config import get_settings
from backend.core.db import connect
from backend.core.events import event_bus
from backend.domains.slack.blocks import (
    ACTION_AL_APPROVE,
    ACTION_AL_REJECT,
    ACTION_LEADERSHIP_ACK,
    ACTION_OPEN_COCKPIT_LINK,
    ACTION_SM_PROPOSE_TOP1,
    ACTION_STAFF_ACCEPT,
    ACTION_STAFF_DECLINE,
    MODAL_AL_REJECT,
    MODAL_STAFF_DECLINE,
)
from backend.domains.slack.bridge import slack_bridge
from backend.domains.slack.handlers import (
    handle_slack_action,
    handle_slack_message,
    handle_slack_view_submission,
    handle_slash_command,
)
from backend.domains.slack.transport import (
    LiveSlackWebTransport,
    RecordingDryRunTransport,
    get_slack_transport,
    set_slack_transport,
)

logger = logging.getLogger(__name__)

_socket_handler: Any = None
_socket_thread: threading.Thread | None = None
_last_error: str | None = None


def is_slack_bolt_installed() -> bool:
    return importlib.util.find_spec("slack_bolt") is not None


def _build_bolt_app(bot_token: str) -> Any:
    from slack_bolt import App

    bolt_app = App(token=bot_token)

    def _resolve_user_name(client: Any, user_id: str | None) -> str:
        if not user_id:
            return "Slack User"
        try:
            info = client.users_info(user=user_id)
            profile = (info.data.get("user") or {}).get("profile") or {}
            return str(profile.get("real_name") or profile.get("display_name") or user_id)
        except (AttributeError, KeyError, RuntimeError, ValueError):
            return user_id

    @bolt_app.event("app_mention")
    def _on_app_mention(event: dict[str, Any], client: Any) -> None:
        enriched = {**event, "user_name": _resolve_user_name(client, event.get("user"))}
        handle_slack_message(enriched)

    @bolt_app.event("message")
    def _on_message(event: dict[str, Any], client: Any) -> None:
        # Handle DMs, #staffing-requests, #leadership-staffing, OR replies inside tracked bot threads
        channel_type = str(event.get("channel_type") or "")
        channel_id = str(event.get("channel") or "")
        settings = get_settings()
        is_dm = channel_type == "im"
        is_watched_channel = channel_id in {
            c for c in (settings.slack_requests_channel, settings.slack_leadership_channel) if c
        }
        is_tracked_thread = False
        if not (is_dm or is_watched_channel) and event.get("thread_ts"):
            conn = connect()
            try:
                row = conn.execute(
                    """
                    SELECT 1 FROM conversation_threads
                    WHERE channel_type = 'slack' AND external_channel_id = ? AND external_thread_ts = ?
                    LIMIT 1
                    """,
                    (channel_id, str(event["thread_ts"])),
                ).fetchone()
                is_tracked_thread = row is not None
            finally:
                conn.close()
        if not (is_dm or is_watched_channel or is_tracked_thread):
            return
        enriched = {**event, "user_name": _resolve_user_name(client, event.get("user"))}
        handle_slack_message(enriched)

    for act_id in (
        ACTION_STAFF_ACCEPT,
        ACTION_STAFF_DECLINE,
        ACTION_AL_APPROVE,
        ACTION_AL_REJECT,
        ACTION_SM_PROPOSE_TOP1,
        ACTION_LEADERSHIP_ACK,
    ):

        @bolt_app.action(act_id)
        def _on_action(ack: Any, body: dict[str, Any]) -> None:
            ack()
            handle_slack_action(body)

    @bolt_app.action(ACTION_OPEN_COCKPIT_LINK)
    def _on_link_click(ack: Any) -> None:
        ack()

    for modal_id in (MODAL_STAFF_DECLINE, MODAL_AL_REJECT):

        @bolt_app.view(modal_id)
        def _on_view(ack: Any, body: dict[str, Any]) -> None:
            ack()
            handle_slack_view_submission(body)

    for cmd_name in ("/staffing", "/staffing-qa"):

        @bolt_app.command(cmd_name)
        def _on_command(ack: Any, command: dict[str, Any], _default_cmd: str = cmd_name) -> None:
            ack()
            handle_slash_command(
                command=str(command.get("command") or _default_cmd),
                text=str(command.get("text") or ""),
                channel_id=str(command.get("channel_id") or ""),
                user_name=str(command.get("user_name") or "Slack User"),
            )

    return bolt_app


def start_slack_integration() -> dict[str, Any]:
    """Attach the post-commit Slack bridge and start Socket Mode if tokens + `slack-bolt` are ready."""
    global _socket_handler, _socket_thread, _last_error
    _last_error = None
    event_bus.add_listener(slack_bridge.on_event)

    settings = get_settings()
    if os.getenv("PYTEST_CURRENT_TEST") or settings.app_env.lower() == "test" or not settings.slack_enabled:
        if get_slack_transport().mode != "dry_run_simulator":
            set_slack_transport(RecordingDryRunTransport())
        logger.info("Slack running in dry_run_simulator mode (test env or Slack tokens unset).")
        return get_slack_runtime_status()

    if not is_slack_bolt_installed():
        _last_error = "slack-bolt not installed. Run `uv sync --extra slack` to enable live Socket Mode."
        logger.warning(_last_error)
        return get_slack_runtime_status()

    try:
        from slack_bolt.adapter.socket_mode import SocketModeHandler

        set_slack_transport(LiveSlackWebTransport(settings.slack_bot_token))
        bolt_app = _build_bolt_app(settings.slack_bot_token)
        _socket_handler = SocketModeHandler(bolt_app, settings.slack_app_token)
        _socket_thread = threading.Thread(
            target=_socket_handler.connect,
            name="mistral-slack-socket-mode",
            daemon=True,
        )
        _socket_thread.start()
        logger.info("Slack Socket Mode connected in background daemon thread.")
    except Exception as exc:
        _last_error = f"Slack Socket Mode startup failed: {exc}"
        logger.exception(_last_error)
        set_slack_transport(RecordingDryRunTransport())

    return get_slack_runtime_status()


def stop_slack_integration() -> None:
    """Cleanly disconnect Socket Mode and detach the EventBus bridge on shutdown."""
    global _socket_handler, _socket_thread
    event_bus.remove_listener(slack_bridge.on_event)
    if _socket_handler is not None:
        try:
            _socket_handler.close()
        except Exception:
            logger.debug("Ignoring SocketModeHandler close error", exc_info=True)
        _socket_handler = None
    _socket_thread = None


def get_slack_runtime_status() -> dict[str, Any]:
    settings = get_settings()
    tx = get_slack_transport()
    connected = False
    if _socket_handler is not None:
        client_obj = getattr(_socket_handler, "client", None)
        is_conn = getattr(client_obj, "is_connected", None)
        connected = bool(is_conn()) if callable(is_conn) else bool(_socket_thread and _socket_thread.is_alive())
    return {
        "mode": tx.mode,
        "slack_enabled": settings.slack_enabled,
        "bolt_installed": is_slack_bolt_installed(),
        "socket_connected": connected,
        "requests_channel": settings.slack_requests_channel or None,
        "sm_channel": settings.slack_sm_channel or None,
        "leadership_channel": settings.slack_leadership_channel or None,
        "demo_mirror_channel": settings.slack_demo_mirror_channel or None,
        "outbox_count": len(tx.list_outbox(limit=200)),
        "last_error": _last_error,
    }
