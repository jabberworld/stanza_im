"""XDG Base Directory persistence: application config and chat history.

Config is stored in ``$XDG_CONFIG_HOME/stanza-im/config.toml`` (default
``~/.config/stanza-im/config.toml``).  Chat history is stored per-JID as JSON
lines in ``$XDG_DATA_HOME/stanza-im/history/`` (default
``~/.local/share/stanza-im/history/``).
"""
from __future__ import annotations

import json
import logging
import os
import time
import tomllib

from stanza_im.include import constants
from stanza_im.include.constants import CONFIG_DIR, CONFIG_FILE

logger = logging.getLogger(__name__)


def _ensure_dirs() -> None:
    # Only the config directory is needed here.  The chat-history directory is
    # per-profile and is created lazily by the history layer; creating it here
    # would run before the active profile is selected and leave an unscoped
    # ``DATA_DIR/history`` next to the profile directories.
    os.makedirs(CONFIG_DIR, exist_ok=True)


def _chmod_private(path: str) -> None:
    """Restrict permissions of a file to the current user (0600)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        logger.warning("Could not chmod %s to 0600", path)


class AttrDict(dict):
    """dict that also exposes its keys as attributes (recursive sections)."""

    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value) -> None:
        self[name] = value

    def _wrap(self) -> "AttrDict":
        for key, value in list(self.items()):
            if isinstance(value, dict) and not isinstance(value, AttrDict):
                self[key] = AttrDict(value)
        return self


class Config:
    """Thin wrapper around the TOML config file.

    Values are exposed as attributes with defaults.  ``save()`` writes the
    whole config back verbatim (only the values that were loaded, plus any
    that have been set) so manual edits are preserved.  Nested sections are
    returned as :class:`AttrDict`, so ``cfg.chat.show_avatars`` works.
    """

    DEFAULTS: dict = {
        "config_version": 1,
        "jid": "",
        "password": "",
        "save_password": False,
        "auto_connect": False,
        "last_status": "online",
        "window": {"width": 300, "height": 600,
                   "x": 0, "y": 0, "maximized": False},
        "chat": {"show_avatars": True, "theme": "", "history_limit": 50,
                 "tab_title_length": 30, "send_ctrl_enter": False,
                 "show_status": True, "show_receipts": True,
                 "muc_show_presence": True, "muc_show_status": True,
                 "muc_show_status_text": True, "whiteboard_show_status": True,
                 "whiteboard_image_upload": "auto",
                 "muc_auto_nick": True, "muc_confirm_leave": True,
                 "muc_minimize_startup": True, "message_styling": True,
                 "transport_invite_display": "events",
                 "message_displayed_sync": True,
                 "mds_displayed_throttle": 3,
                 "unfocused_counts_as_read": True,
                 "allow_incoming_edits": True,
                 "allow_incoming_deletions": True,
                 "allow_moderation": True,
                 "confirm_retraction": False, "input_height": 60,
                 "text_scale": 1.0, "media_preview": "images",
                 "image_limit_chat_mb": 5,
                 "image_limit_conference_mb": 2,
                 "idle_unload_minutes": 10, "muc_name_source": "from_name",
                 "open_incoming_tab": "except_low",
                 "spellcheck_enabled": True,
                 "spellcheck_languages": [], "renderer": "webengine"},
        "chat_window": {"width": 640, "height": 480,
                        "x": 0, "y": 0, "maximized": False},
        "media_viewer": {"width": 900, "height": 680,
                         "x": 0, "y": 0, "maximized": False},
        "emoji": {"recent": []},
        "map": {"tiles_url": "https://tile.openstreetmap.org",
                "tile_cache_mb": 64, "tile_cache_days": 14.0,
                "follow": True,
                "window": {"width": 700, "height": 520,
                           "x": 0, "y": 0, "maximized": False}},
        "application": {"close_to_tray": True, "history_limit": 50,
                         "tab_title_length": 30},
        # Startup / memory tuning (Preferences → «Stanza IM» → «Производительность»).
        "performance": {
            # Show the login window before the heavy widgets are built.
            "defer_ui_build": True,
            # OMEMO backends: "off" = never load them; "lazy" = find_spec at
            # startup, real import on login; "startup" = eager import during
            # startup.
            "omemo_load_mode": "lazy",
            # Call engine (aiortc/av): "off" = never load it; "lazy" = load on
            # the first call; "startup" = load when the client is created.
            "calls_load_mode": "lazy",
            # Web engine: "off" = no QtWebEngine at all (plain QTextBrowser
            # chats, no media previews); "no_preview" = WebEngine but no media
            # previews; "full" = WebEngine with previews (per chat.media_preview).
            "webengine_mode": "full",
            # Chromium memory profile: "off" / "moderate" / "aggressive".
            "webengine_memory_mode": "moderate",
            # HTTP cache cap of the default WebEngine profile (MB, 0 = off).
            "webengine_cache_mb": 50,
            # Qt Multimedia FFmpeg hardware video decoding.  Off by default:
            # the VAAPI HEVC path crashes on seek (AVHWFramesContext mapping).
            # Applied before QApplication, so changing it needs a restart.
            "qtmm_hw_decode": False,
        },
        "connection": {"auto_join_conferences": True,
                        "save_status_message": True, "resource": "jabbim",
                        "resource_mode": "hostname",
                        "priority_mode": "status", "priority": 50,
                        "override_host": False, "host": "", "port": 5222,
                        "proxy_mode": "none",
                        "proxy_host": "", "proxy_port": 0,
                        "file_proxy_mode": "auto", "file_proxy_manual": "",
                        "stun_turn_mode": "auto", "stun_turn_manual": "",
                        "keepalive": True,
                        "stream_management": True,
                        "csi": True,
                        "csi_keep_active_for_typing_osd": False,
                        "tls_mode": "prefer",
                        "starttls_mode": "always",
                        "allow_invalid_cert": False,
                        "pep_sweep_interval": 0,
                        "message_carbons": True,
                        "offline_on_suspend": True,
                        "conference_servers": [], "service_servers": []},
        "privacy": {"send_software": True, "send_typing_notifications": True,
                     "send_activity_notifications": True, "send_chatstates": True},
        "omemo": {"enabled": True, "blind_trust": True, "alias_sync": True,
                  "auto_enable": True, "show_warnings": True,
                  "default_mode": "off"},
        "files": {"auto_accept": False, "download_notifications": True,
                  "download_dir": "", "verify_hashes": True,
                  "encryption": "prefer"},
        "devices": {"audio_input": "", "audio_output": "", "video_input": "",
                    "camera_mode": "", "screen_share_fps": 5,
                    "screen_share_max_width": 1920,
                    "screen_share_max_height": 1080},
        "calls": {"auto_accept": False, "audio_codec": "auto",
                  "video_codec": "auto", "audio_bitrate_kbps": 96,
                  "video_bitrate_kbps": 1000, "video_max_height": 0,
                  "motion_boost": False, "incoming_max_kbps": 0,
                  "pip": True},
        "appearance": {"chat_theme": "", "muc_theme": "",
                        "emoticon_theme": "default/smileys.cfg",
                        "media_preview_size": 200,
                        "media_cache_days": 30,
                        "media_cache_mb": 128,
                        "muc_highlight": "both",
                        "roster_bg_color": "",
                        "roster_group_bg_color": "",
                        "chat_bg_color": "",
                        "muc_highlight_color": "#e53935",
                        "colored_muc_nicks": True,
                        "roster_show_avatars": True,
                        "roster_show_activity": True,
                        "roster_show_mood": True,
                        "roster_show_clients": True,
                        "roster_show_offline": True,
                        "roster_show_offline_groups": False,
                        "roster_sort_by_status": True,
                        "roster_sort_by_unread": True,
                        "roster_show_groups": True,
                        "roster_show_self": False,
                        "roster_collapsed_groups": [],
                        "muc_show_avatars": True,
                        "muc_show_clients": True,
                        "muc_show_hats": True,
                        "muc_participant_width": 0,
                        "interface_mode": "separate",
                        "roster_font": "", "roster_font_size": 0,
                        "chat_font": "", "chat_font_size": 0,
                        "osd_font": "", "osd_font_size": 0,
                        "osd_bg_color": "#282828", "osd_font_color": "#ffffff",
                        "osd_opacity": 92,
                        "nick_font": "", "nick_font_size": 0,
                        "participant_font": "", "participant_font_size": 0,
                        "muc_subject_font": "", "muc_subject_font_size": 0,
                        "input_font": "", "input_font_size": 0,
                        "menu_font": "", "menu_font_size": 0,
                        "tab_font": "", "tab_font_size": 0,
                        "selector_font": "", "selector_font_size": 0,
                        "tooltip_font": "", "tooltip_font_size": 0,
                        "service_browser_font": "",
                        "service_browser_font_size": 0,
                        "prefs_nav_font": "", "prefs_nav_font_size": 0,
                        "avatar_radius": 20,
                        "tooltip_avatar_size": 64},
        "notifications": {"tray_blink": True,
                           "tray_conference": "mention",
                           "popups": "system",
                           "sound_theme": "default",
                           "sound_any_message": False,
                           "sound_first_message": False,
                           "sound_muc_mention": False,
                           "sound_on_send": False,
                           "sound_ft_start": False,
                           "sound_ft_finish": False,
                           "sound_contact_online": False,
                           "sound_contact_offline": False,
                           "sound_low_priority_message": False,
                           "sound_low_priority_muc": False,
                           "sound_call_incoming": True,
                           "osd_enabled": False, "osd_message": True,
                           "osd_file": True, "osd_typing": False,
                           "osd_status": "available",
                           "osd_conference": "mention",
                           "osd_topdown": True, "osd_duration": 5,
                           "osd_max": 3, "osd_x": 0, "osd_y": 0,
                           "osd_width": 280},
        "status": {"auto_away": False, "away_minutes": 5,
                   "auto_xa": False, "xa_minutes": 15,
                   "auto_status_message": "",
                   "message": "", "mood": "", "activity": ""},
        "ui": {"close_to_tray": True, "language": ""},
        # Plugin registry: plugin id -> enabled flag (see stanza_im/plugins).
        "plugins": {},
        # Per-plugin settings: plugin id -> {key: value} (see plugins registry).
        "plugin_settings": {},
    }

    def __init__(self):
        self._data: dict = {k: AttrDict(v)._wrap() if isinstance(v, dict) else v
                            for k, v in self.DEFAULTS.items()}
        self.load()

    @classmethod
    def defaults(cls) -> "Config":
        """A ``Config`` carrying only the built-in defaults (no file read).

        Used by the Preferences «Reset to defaults» button to get the
        first-run values for the current page.
        """
        cfg = cls.__new__(cls)
        cfg._data = {k: (AttrDict(v)._wrap() if isinstance(v, dict) else v)
                     for k, v in cls.DEFAULTS.items()}
        return cfg

    # ── Loading / saving ─────────────────────────────────────────

    @staticmethod
    def _migrate_legacy_colors(appearance: dict) -> None:
        """Replace the old forced light background defaults with system colours.

        Older builds stored the light defaults in the config, so a dark Qt
        theme ended up with white roster/chat surfaces.  Empty values now mean
        "use the palette"; a value the user picks explicitly stays untouched
        after this one-time migration.
        """
        if appearance.get("roster_bg_color") == "#ffffff":
            appearance["roster_bg_color"] = ""
        if appearance.get("roster_group_bg_color") == "#ececec":
            appearance["roster_group_bg_color"] = ""
        if appearance.get("chat_bg_color") == "#ffffff":
            appearance["chat_bg_color"] = ""

    def load(self) -> None:
        """Load config from disk (missing file → defaults)."""
        _ensure_dirs()
        if not os.path.isfile(CONFIG_FILE):
            return
        try:
            with open(CONFIG_FILE, "rb") as fh:
                data = tomllib.load(fh)
        except (tomllib.TOMLDecodeError, OSError) as exc:
            logger.warning("Could not parse %s: %s", CONFIG_FILE, exc)
            return

        try:
            raw_version = int(data.get("config_version", 0) or 0)
        except (TypeError, ValueError):
            raw_version = 0
        for key, value in data.items():
            if key in self.DEFAULTS and isinstance(value, type(self.DEFAULTS[key])):
                # Deep-merge so default keys survive partial TOML sections.
                if isinstance(value, dict):
                    merged = AttrDict({**self.DEFAULTS[key], **value})._wrap()
                else:
                    merged = value
                self._data[key] = merged
            elif key not in self.DEFAULTS:
                self._data[key] = value
        if raw_version < 1:
            appearance = self._data.get("appearance")
            if isinstance(appearance, dict):
                self._migrate_legacy_colors(appearance)
            self._data["config_version"] = 1

    def save(self) -> None:
        """Write config to disk with 0600 permissions."""
        _ensure_dirs()
        tmp_path = CONFIG_FILE + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as fh:
                self._write_toml(fh, self._data)
            os.replace(tmp_path, CONFIG_FILE)
            _chmod_private(CONFIG_FILE)
        except OSError as exc:
            logger.warning("Could not save config: %s", exc)

    @staticmethod
    def _write_toml(fh, data: dict) -> None:
        """Minimal recursive TOML writer (nested dicts as dot-tables)."""

        def _write(fh, data: dict, prefix: str) -> None:
            scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
            tables = {k: v for k, v in data.items() if isinstance(v, dict)}
            if scalars:
                if prefix:
                    fh.write(f"[{prefix}]\n")
                for key, value in scalars.items():
                    # ensure_ascii=False keeps non-BMP characters (emoji) as
                    # literal UTF-8: escape sequences like "\ud83d" are single
                    # surrogates and rejected by TOML parsers.  The file is
                    # already opened with encoding="utf-8".
                    fh.write(
                        f"{key} = {json.dumps(value, ensure_ascii=False)}\n")
                fh.write("\n")
            for key, value in tables.items():
                _write(fh, value, f"{prefix}.{key}" if prefix else key)

        _write(fh, data, "")

    # ── Attribute access ──────────────────────────────────────────

    def get(self, key: str, default=None):
        return self._data.get(key, default)

    def set(self, key: str, value) -> None:
        self._data[key] = value

    def __getattr__(self, name: str):
        try:
            return self._data[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("_"):
            super().__setattr__(name, value)
        else:
            self._data[name] = value

    def as_dict(self) -> AttrDict:
        """Return the underlying data as a plain dict (for TOML writing)."""
        return self._data


# ── Chat history ──────────────────────────────────────────────────


def history_path(jid: str) -> str:
    """Return the JSON-lines file for a single JID's history."""
    safe = jid.lower().replace("/", "_")
    return os.path.join(constants.history_dir(), f"{safe}.jsonl")


def save_history_entry(jid: str, direction: str, body: str,
                       timestamp: str | None = None, sender: str = "") -> None:
    """Append one message to the history log for *jid*.

    *direction* is "incoming" or "outgoing"; *sender* is the display name
    (for outgoing this is typically the local nick).
    """
    try:
        os.makedirs(constants.history_dir(), exist_ok=True)
        entry = {
            "direction": direction,
            "sender": sender,
            "body": body,
            "timestamp": timestamp or time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with open(history_path(jid), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            _chmod_private(history_path(jid))
    except OSError as exc:
        logger.warning("Could not save history for %s: %s", jid, exc)


def load_history(jid: str, limit: int = 200) -> list[dict]:
    """Read recent history entries for *jid* (oldest first, capped at
    *limit*)."""
    path = history_path(jid)
    if not os.path.isfile(path):
        return []
    entries: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError as exc:
        logger.warning("Could not read history for %s: %s", jid, exc)
        return []
    return entries[-limit:]
