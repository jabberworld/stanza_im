"""Chat theme engine — generates HTML from Adium-style chat skin templates."""
from __future__ import annotations

import logging
import os
import re
from html import escape as html_escape
from urllib.parse import quote

from PyQt6 import QtCore, QtGui

from stanza_im.include.constants import CHATSKINS_DIR
from stanza_im.include.emoticons import normalize_skin, smile_to_html
from stanza_im.include.utils import escape_html, restore_url_tokens
from stanza_im.include import hats as hats_mod
from stanza_im.include import media as media_mod
from stanza_im.i18n import tr
from stanza_im.ui import theme

_logger = logging.getLogger(__name__)

_HIGHLIGHT_COLOR = "#e53935"


def mention_pattern(nick: str) -> "re.Pattern[str]":
    """Compile the MUC mention matcher for *nick*.

    A mention is bounded on both sides by a non-letter/non-digit (Unicode
    aware), so punctuation stays allowed ("rain:", "rain?") while substrings
    of longer words ("brain", "Ukraine") never match.
    """
    return re.compile(r"(?<![^\W_])(%s)(?![^\W_])" % re.escape(nick),
                      re.IGNORECASE)


def mentions_nick(text: str, nick: str) -> bool:
    """True when *text* mentions *nick* (the same rule as the highlight)."""
    if not nick or not text:
        return False
    return mention_pattern(nick).search(text) is not None

_MEDIA_CSS = """
.stanza-media-card { display: block; margin: 3px 0; }
.stanza-file-meta { display: block; margin-top: 2px; font-size: 11px;
                    color: #777; word-break: break-all; }
.stanza-media-desc { display: block; margin-top: 3px; color: inherit;
                     white-space: pre-wrap; word-break: break-word; }
.stanza-media { display: inline-block; margin: 3px 0; vertical-align: top; }
.stanza-media-thumb { border-radius: 6px; max-width: 100%; height: auto;
                      cursor: pointer; background: rgba(0,0,0,.06); display: block; }
.stanza-media-loading .stanza-media-thumb { min-width: 80px; min-height: 60px; }
.stanza-media audio { max-width: 340px; }
.stanza-media video { max-width: 100%; border-radius: 6px; background: #000;
                      display: block; }
.stanza-media-open { display: inline-block; margin-top: 2px; font-size: 11px;
                     color: #1a73e8; }
.stanza-media-video-fallback { position: relative; }
.stanza-media-video-fallback::after { content: "\\25B6"; position: absolute;
                     left: 50%; top: 50%; transform: translate(-50%, -50%);
                     width: 34px; height: 34px; border-radius: 50%;
                     background: rgba(0,0,0,.58); color: #fff; font-size: 15px;
                     line-height: 34px; text-align: center; pointer-events: none; }
.stanza-media-gated { position: relative; border-radius: 6px;
                      background: rgba(0,0,0,.06); overflow: hidden; }
.stanza-media-load { position: absolute; left: 50%; top: 50%;
                     transform: translate(-50%, -50%);
                     display: inline-block; padding: 5px 9px;
                     border-radius: 5px; background: rgba(255,255,255,.92);
                     color: #1a73e8; font-size: 11px; text-decoration: none;
                     white-space: nowrap; }
.stanza-inline-media { display: inline-block; vertical-align: middle;
                       margin: 2px 4px; text-decoration: none; }
.stanza-inline-thumb { height: 96px !important; width: auto !important;
                       max-width: 160px !important; max-height: 96px !important;
                       object-fit: contain; margin: 0 !important;
                       vertical-align: middle; }
.stanza-inline-chip { padding: 2px 7px; border-radius: 7px;
                      background: rgba(127,127,127,.16); font-size: 12px;
                      line-height: 18px; white-space: nowrap; }
.stanza-inline-chip .stanza-inline-badge { font-size: 12px; }
.stanza-gallery { display: flex; flex-wrap: wrap; gap: 4px;
                  margin: 4px 0; max-width: 100%; align-items: flex-start; }
.stanza-gallery-item { display: inline-block; position: relative;
                      margin: 0; vertical-align: top; }
.stanza-gallery-item .stanza-media { margin: 0; }
.stanza-gallery-item .stanza-media-thumb { width: 150px; height: 105px;
                  max-width: 150px; max-height: 105px; object-fit: cover; }
.stanza-gallery-index { position: absolute; top: 5px; right: 5px;
                  z-index: 2; padding: 0 5px; border-radius: 7px;
                  background: rgba(0,0,0,.65); color: #fff;
                  font-size: 11px; line-height: 16px; font-weight: bold;
                  opacity: 0; transition: opacity .12s; pointer-events: none; }
.stanza-gallery-item:hover .stanza-gallery-index,
.stanza-gallery-item:focus-within .stanza-gallery-index { opacity: 1; }
"""

_HATS_CSS = """
.stanza-hat { display: inline-block; margin-left: 4px; padding: 0 5px;
              border-radius: 7px; font-size: 9px; font-weight: normal;
              line-height: 14px; vertical-align: middle; white-space: nowrap;
              background: rgba(0,0,0,.08); }
"""

# XEP-0424: the inline delete button lives in every template, but only our
# own messages (data-stanza-outgoing) may be retracted.
_DELETE_CSS = """
.stanza-message:not([data-stanza-outgoing="1"]) .message_actions a.action-delete
    { display: none; }
.stanza-message[data-retracted="1"] .message_actions a.action-delete
    { display: none; }
"""

# XEP-0444: reaction chips under a message; the reaction action button sits
# first among the situational message actions.
_REACTION_CSS = """
.stanza-reactions { display: block; margin: 2px 0 0 4px; line-height: 1.4; }
/* Align the chips with the message text, i.e. past the avatar when the skin
   floats one (minimal-mod); skins without avatars (candy) override this. */
.placeholder ~ .stanza-reactions,
.placeholder_next ~ .stanza-reactions { margin-left: 30px; }
.placeholder[visible*="buddy_icon.png"] ~ .stanza-reactions,
.placeholder_next[visible*="buddy_icon.png"] ~ .stanza-reactions { margin-left: 0; }
.stanza-reaction { display: inline-block; margin: 0 3px 2px 0; padding: 0 6px;
                   border-radius: 9px; font-size: 12px; cursor: pointer;
                   background: rgba(0,0,0,.08); white-space: nowrap; }
.stanza-reaction:hover { background: rgba(0,0,0,.16); }
.stanza-reaction[data-mine="1"] { background: rgba(42,111,176,.22); }
.stanza-reaction .reaction-count { font-size: 10px; color: #555;
                                   margin-left: 3px; }
"""

_QUICK_RESPONSE_CSS = """
.stanza-quick-responses, .stanza-quick-actions {
    display: block; margin: 4px 0 0 4px; line-height: 1.6;
}
.placeholder ~ .stanza-quick-responses, .placeholder ~ .stanza-quick-actions,
.placeholder_next ~ .stanza-quick-responses,
.placeholder_next ~ .stanza-quick-actions { margin-left: 30px; }
.placeholder[visible*="buddy_icon.png"] ~ .stanza-quick-responses,
.placeholder[visible*="buddy_icon.png"] ~ .stanza-quick-actions,
.placeholder_next[visible*="buddy_icon.png"] ~ .stanza-quick-responses,
.placeholder_next[visible*="buddy_icon.png"] ~ .stanza-quick-actions {
    margin-left: 0;
}
.stanza-quick-response, .stanza-quick-action {
    display: inline-block; margin: 0 4px 3px 0; padding: 2px 9px;
    border: 1px solid rgba(42,111,176,.45); border-radius: 10px;
    color: #1a5f9e; background: rgba(42,111,176,.08);
    font-size: 12px; line-height: 1.4; text-decoration: none;
    cursor: pointer; white-space: normal;
}
.stanza-quick-response:hover, .stanza-quick-action:hover {
    background: rgba(42,111,176,.18);
}
.stanza-quick-action { border-style: dashed; }
"""

_MAX_REACTION_CHIPS = 6

# The "unread messages" separator.  The size is relative so the label always
# stays one step below the chat text and follows the chat font setting as well
# as the Ctrl+wheel zoom (both rescale the page, not this rule).
_UNREAD_CSS = """
.stanza-unread { margin: 8px 2px 6px; padding-top: 3px; text-align: center;
                 font-size: 0.85em; color: #888;
                 border-top: 1px solid rgba(127,127,127,.45); }
.receipt-row { display: block; white-space: nowrap; }
.receipt-row .read-receipt,
.receipt-row .delivery { display: inline; margin-left: 4px; cursor: help; }
"""

_emoji_font_family_cache: str | None = None


def _emoji_font_family() -> str:
    """Colour-emoji font family for reaction chips (``""`` when absent).

    Resolved lazily through :func:`stanza_im.ui.emoji_picker_dialog.
    emoji_font_family` so the chat chips match the picker; the result is cached
    because it is read on every page render.
    """
    global _emoji_font_family_cache
    if _emoji_font_family_cache is None:
        try:
            from stanza_im.ui.emoji_picker_dialog import emoji_font_family
            _emoji_font_family_cache = emoji_font_family()
        except Exception:  # noqa: BLE001 - Qt may be unavailable (tests)
            _emoji_font_family_cache = ""
    return _emoji_font_family_cache


def _render_reactions_chips(reactions) -> str:
    """Render XEP-0444 reaction chips (emoji + count), capped with a "+k".

    *reactions* is a list of ``{"emoji", "count", "mine", "title"}`` dicts.
    """
    if not reactions:
        return ""
    # Order by count (desc); ties keep the caller's order (emoji codepoint).
    ordered = sorted(reactions, key=lambda r: -int(r.get("count", 0)))
    shown = ordered[:_MAX_REACTION_CHIPS]
    out = []
    for item in shown:
        emoji = str(item.get("emoji") or "")
        if not emoji:
            continue
        count = max(1, int(item.get("count", 1)))
        mine = ' data-mine="1"' if item.get("mine") else ""
        tip = html_escape(str(item.get("title") or emoji), quote=True)
        out.append(
            '<span class="stanza-reaction" data-emoji="%s"%s title="%s">%s'
            '<span class="reaction-count">%d</span></span>'
            % (html_escape(emoji, quote=True), mine, tip, escape_html(emoji),
               count))
    extra = len(ordered) - len(shown)
    if extra > 0:
        out.append('<span class="stanza-reaction reaction-more"'
                   ' data-reactions-more="1" title="%s">%s</span>'
                   % (html_escape(tr("reaction_list_title"), quote=True),
                      escape_html(tr("reaction_more", n=extra))))
    return "".join(out)


def _render_quick_buttons(quick, ref: str = "", active: bool = True) -> str:
    """Render XEP-0439 response/action buttons under a message body."""
    if not isinstance(quick, dict):
        return ""
    ref = quote(str(ref or ""), safe="")
    responses = quick.get("responses") if active else []
    parts: list[str] = []
    for item in responses or []:
        if not isinstance(item, dict):
            continue
        value = str(item.get("value") or "")
        if not value:
            continue
        label = str(item.get("label") or value)
        lang = str(item.get("lang") or "")
        href = ("stanza:quick:response/%s/%s/%s"
                % (ref, quote(value, safe=""), quote(lang, safe="")))
        parts.append(
            '<a class="stanza-quick-response" href="%s" title="%s">%s</a>'
            % (href, escape_html(label), escape_html(label)))
    for item in (quick.get("actions") or []):
        if not isinstance(item, dict):
            continue
        action_id = str(item.get("id") or "")
        if not action_id:
            continue
        label = str(item.get("label") or action_id)
        href = "stanza:quick:action/%s/%s" % (
            ref, quote(action_id, safe=""))
        parts.append(
            '<a class="stanza-quick-action" href="%s" title="%s">%s</a>'
            % (href, escape_html(label), escape_html(label)))
    if not parts:
        return ""
    response_html = "".join(
        part for part in parts if 'class="stanza-quick-response"' in part)
    action_html = "".join(
        part for part in parts if 'class="stanza-quick-action"' in part)
    out = ""
    if response_html:
        out += '<div class="stanza-quick-responses">%s</div>' % response_html
    if action_html:
        out += '<div class="stanza-quick-actions">%s</div>' % action_html
    return out


def _qwebchannel_js() -> str:
    """Return the ``qwebchannel.js`` glue ($undefined if unavailable).

    Prefers Qt's bundled resource (``:/qtwebchannel/qwebchannel.js``) and
    falls back to the copy shipped in ``resources/qwebchannel.js`` so the
    ``window.bridge`` channel works even when the resource is missing.
    """
    try:
        fh = QtCore.QFile(":/qtwebchannel/qwebchannel.js")
        if fh.open(QtCore.QIODevice.OpenModeFlag.ReadOnly):
            try:
                js = bytes(fh.readAll()).decode("utf-8", "replace")
                if js.strip():
                    return js
            finally:
                fh.close()
    except ImportError:
        pass
    bundled = os.path.join(CHATSKINS_DIR, os.pardir, "qwebchannel.js")
    if os.path.isfile(bundled):
        with open(bundled, "r", encoding="utf-8") as fh:
            js = fh.read()
            if js.strip():
                return js
    _logger.warning("qwebchannel.js not found (Qt resource or bundled copy)")
    return ""


def _webchannel_script() -> str:
    """Inline QWebChannel glue so Python↔JS bridge works across pages.

    Reads Qt's bundled ``qwebchannel.js`` (or the packaged copy in
    ``resources/``) and installs ``window.bridge`` plus a scroll reporter.
    Click routing does NOT live here: anchors (links, mentions, replies, MAM)
    navigate to their ``href`` and are intercepted on the C++ side via
    ``QWebEnginePage.acceptNavigationRequest`` (``ChatView._accept_navigation``).
    Returns '' only when the script itself is unavailable.
    """
    js = _qwebchannel_js()
    if not js:
        return ""
    return f"""<script>
{js}
document.addEventListener('DOMContentLoaded', function () {{
    new QWebChannel(qt.webChannelTransport, function (channel) {{
        window.bridge = channel.objects.bridge;
        if (window.__stanzaScrollInstalled) return;
        window.__stanzaScrollInstalled = true;
        var last = 0;
        function onScroll() {{
            var now = Date.now();
            if (now - last < 120) return;
            last = now;
            var st = window.scrollY || 0;
            var sh = document.body.scrollHeight;
            var ih = window.innerHeight;
            var max = Math.max(1, sh - ih);
            if (window.bridge && window.bridge.on_scroll_fraction) {{
                window.bridge.on_scroll_fraction(Math.min(1, st / max));
            }}
            if (st <= ih && window.bridge && window.bridge.on_near_top) {{
                window.bridge.on_near_top();
            }}
        }}
        window.addEventListener('scroll', onScroll);
    }});
}});
</script>
"""


class ChatThemeFactory:
    """Loads Adium-style chat skin templates and generates HTML for messages."""

    def __init__(self, skin_dir: str | None = None,
                 emoticon_skin: str = "default/smileys.cfg"):
        self._skin_dir = skin_dir or os.path.join(CHATSKINS_DIR, "minimal-mod")
        self._templates: dict[str, str] = {}
        self._css: str = ""
        self._header: str = ""
        self._footer: str = ""
        self._status_template: str = ""
        self._variants: dict[str, str] = {}
        self._current_variant_css: str = ""
        self._emoticon_skin = emoticon_skin
        self._unicode_smiley_replace = True
        self._message_styling = True
        self._highlight_mode = "both"
        self._media = None
        self._media_mode = "none"
        self._media_size = 200
        self._media_limit_mb = 0
        self._font_family = ""
        self._font_size_pt = 0
        self._nick_font_family = ""
        self._nick_font_size_pt = 0
        self._chat_bg_color = ""
        self._chat_text_color = ""
        self._chat_muted_color = ""
        self._chat_separator_color = ""
        self._highlight_color = _HIGHLIGHT_COLOR
        self._load_templates()

    def _load_templates(self) -> None:
        base = self._skin_dir

        def _read(rel):
            path = os.path.join(base, rel)
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
            return ""

        self._templates["incoming"] = _read("Incoming/Content.html")
        self._templates["incoming_next"] = _read("Incoming/NextContent.html")
        self._templates["outgoing"] = _read("Outgoing/Content.html")
        self._templates["outgoing_next"] = _read("Outgoing/NextContent.html")
        self._css = _read("main.css")
        self._header = _read("Header.html")
        self._footer = _read("Footer.html")
        self._status_template = _read("Status.html")

        # Load CSS variants
        variants_dir = os.path.join(base, "Variants")
        if os.path.isdir(variants_dir):
            for fn in os.listdir(variants_dir):
                if fn.endswith(".css"):
                    name = fn[:-4]
                    with open(os.path.join(variants_dir, fn), "r", encoding="utf-8") as f:
                        self._variants[name] = f.read()

    def variant_names(self) -> list[str]:
        return sorted(self._variants.keys())

    def set_variant(self, name: str) -> None:
        self._current_variant_css = self._variants.get(name, "")

    def set_emoticon_skin(self, skin: str) -> None:
        self._emoticon_skin = normalize_skin(skin)

    def set_unicode_smiley_replace(self, enabled: bool) -> None:
        """Toggle text-smiley → unicode-emoji substitution (unicode skin)."""
        self._unicode_smiley_replace = bool(enabled)

    @property
    def emoticon_skin(self) -> str:
        """The active emoticon set id (``<dir>/smileys*.cfg``)."""
        return self._emoticon_skin

    def set_message_styling(self, enabled: bool) -> None:
        """Enable/disable XEP-0393 message styling in rendered bodies."""
        self._message_styling = bool(enabled)

    def set_highlight_mode(self, mode: str) -> None:
        """Set the MUC mention highlight style: "bold" | "color" | "both"."""
        self._highlight_mode = mode or "both"

    def set_media_preview(self, service, mode: str = "none",
                          size: int = 200, limit_mb: int = 0) -> None:
        """Attach a :class:`MediaPreviewService` and its policy.

        The factory is the single source of truth for the preview policy: the
        mode/size are pushed into the service too, so it never keeps a stale
        default that would silently drop audio/video embeds.
        """
        self._media = service
        self._media_mode = mode or "none"
        try:
            self._media_size = int(size or 200)
        except (TypeError, ValueError):
            self._media_size = 200
        try:
            self._media_limit_mb = max(0, int(limit_mb or 0))
        except (TypeError, ValueError):
            self._media_limit_mb = 0
        if service is not None:
            service.set_mode(self._media_mode)
            service.set_size(self._media_size)

    def set_chat_font(self, family: str = "", size: int = 0) -> None:
        """Set the chat base-font override (*family*, point size).

        An empty family / zero size keeps the skin's defaults.  The override
        is appended to the page CSS (last style block, ``!important``), so it
        wins over themes that hard-code their own font on the message text.
        Avatars and media are unaffected — only text.  Applies to the HTML
        (WebEngine) rendering; the QTextBrowser fallback keeps its document
        font scaled by the zoom factor only.
        """
        self._font_family = family or ""
        try:
            self._font_size_pt = int(size or 0)
        except (TypeError, ValueError):
            self._font_size_pt = 0

    def chat_font(self) -> tuple[str, int]:
        """Return the current (family, size-in-points) font override."""
        return self._font_family, self._font_size_pt

    def set_nick_font(self, family: str = "", size: int = 0) -> None:
        """Set the chat nickname font override (*family*, point size).

        Applies to the message sender label only: ``.sender`` in the generated
        CSS, which is injected into the theme's own ``%sender%`` position when
        the skin packs no ``class="sender"`` on its sender element.  An empty
        family / zero size makes nicknames simply inherit the chat font.
        """
        self._nick_font_family = family or ""
        try:
            self._nick_font_size_pt = int(size or 0)
        except (TypeError, ValueError):
            self._nick_font_size_pt = 0

    def nick_font(self) -> tuple[str, int]:
        """Return the current (family, size-in-points) nickname override."""
        return self._nick_font_family, self._nick_font_size_pt

    def set_chat_bg_color(self, color: str = "", text_color: str = "",
                          muted_color: str = "") -> None:
        """Set the chat background override (hex ``#rrggbb``).

        Empty/invalid values keep the skin's own body background.  The color
        is injected as a ``body`` CSS rule that also clears the skin's
        ``background-image`` so the chosen shade actually shows (e.g. the
        ``minimal-mod`` tiled image would otherwise still paint on top).

        *text_color*/*muted_color* keep the chat readable when the background
        comes from a dark system palette; when omitted they are derived from
        the background.
        """
        if color and QtGui.QColor(str(color)).isValid():
            background = QtGui.QColor(str(color))
            self._chat_bg_color = background.name()
            text = QtGui.QColor(str(text_color or ""))
            if not text.isValid():
                text = theme.contrasting_text(background)
            self._chat_text_color = text.name()
            muted = QtGui.QColor(str(muted_color or ""))
            if not muted.isValid():
                muted = theme.muted_color(text, background)
            self._chat_muted_color = muted.name()
            if background.lightnessF() >= 0.5:
                self._chat_separator_color = "#cccccc"
            else:
                self._chat_separator_color = theme.muted_color(
                    text, background, 0.20).name()
        else:
            self._chat_bg_color = ""
            self._chat_text_color = ""
            self._chat_muted_color = ""
            self._chat_separator_color = ""

    def set_highlight_color(self, color: str = "") -> None:
        """Set the MUC mention highlight color (hex ``#rrggbb``)."""
        if color and QtGui.QColor(str(color)).isValid():
            self._highlight_color = QtGui.QColor(str(color)).name()
        else:
            self._highlight_color = _HIGHLIGHT_COLOR

    def _font_override_css(self) -> str:
        """CSS that forces the configured family/size on the chat text."""
        css = ""
        if self._font_family or self._font_size_pt:
            family = self._font_family or "sans-serif"
            size = self._font_size_pt or 13
            safe_family = family.replace("\\", "\\\\").replace("'", "\\'")
            css += (
                f"body {{ font-family: '{safe_family}' !important; "
                f"font-size: {size}pt !important; }}"
                "\n.sender, .fromstatus, .next_label, .time_initial, "
                "#chat .stanza-action, #chat .stanza-reply "
                "{ font-family: inherit !important; }")
        if self._nick_font_family or self._nick_font_size_pt:
            family = self._nick_font_family or self._font_family or "sans-serif"
            size = (self._nick_font_size_pt or self._font_size_pt or 13)
            safe_family = family.replace("\\", "\\\\").replace("'", "\\'")
            css += (f"\n.sender {{ font-family: '{safe_family}' !important; "
                    f"font-size: {size}pt !important; }}")
        if self._chat_bg_color:
            text = self._chat_text_color or "#000000"
            muted = self._chat_muted_color or text
            separator = self._chat_separator_color or "#cccccc"
            css += (
                f"\nbody {{ background-color: {self._chat_bg_color} "
                f"!important; background-image: none !important; "
                f"color: {text} !important; }}"
                f"\n.sender, .fromstatus, .next_label, .message, "
                f".context_message, .stanza-file-meta, "
                f".message_actions button, "
                f".message_actions a.action-reply, "
                f".message_actions a.action-delete {{ color: {text}; }}"
                f"\n.time_initial, .typing-indicator, .stanza-action, "
                f".stanza-action .time, .stanza-reply, "
                f".stanza-reply .reply-quote, .stanza-unread, .delivery, "
                f".read-receipt, .stanza-edited, .stanza-retracted, "
                f".stanza-retracted-text {{ color: {muted} !important; }}"
                f"\n.container, .container_next {{ border-top-color: "
                f"{separator} !important; }}"
                f"\n.stanza-reply {{ border-left-color: {muted} !important; "
                f"background: rgba(127,127,127,.12) !important; }}"
                f"\n.message_actions {{ background: "
                f"rgba(127,127,127,.18) !important; }}"
                f"\n.message_actions button:hover, "
                f".message_actions a.action-reply:hover, "
                f".message_actions a.action-delete:hover {{ background: "
                f"rgba(127,127,127,.28) !important; }}")
        family = _emoji_font_family()
        if family:
            safe = family.replace("\\", "\\\\").replace("'", "\\'")
            css += (f"\n#chat .stanza-reaction {{ font-family: '{safe}' "
                    f"!important; }}")
        return css

    def _transform_body(self, body: str, styled: bool = True,
                        highlight_nick: str = "", geo_ref: str = "",
                        markup: dict | None = None,
                        allow_media: bool = True,
                        inline_media=None) -> str:
        """Turn a plain-text body into message HTML.

        With a XEP-0394 *markup* the structured parser runs first (it is the
        authoritative styling and takes precedence over XEP-0393).  Otherwise
        the XEP-0393 parser runs and delegates plain-text regions to
        :meth:`_body_fragment`, so URLs/emoticons still apply inside styled
        spans but never inside ``<code>``/``<pre>``.  *geo_ref* is the message
        id used by XEP-0308 corrections, embedded in the ``stanza:geo:`` link
        so an open map window can follow the fixes.  *allow_media* is False for
        the QML renderer, which draws the media card itself: a rich-text
        ``<img>`` data URI would make ``TextEdit`` decode the same thumbnail a
        second time.
        """
        if self._message_styling and styled:
            if markup:
                from stanza_im.xmpp import message_markup
                try:
                    return message_markup.render(
                        body, markup,
                        lambda raw: self._body_fragment(
                            raw, highlight_nick, geo_ref,
                            allow_media=allow_media,
                            inline_media=inline_media))
                except Exception:
                    pass
            else:
                from stanza_im.xmpp import message_styling
                try:
                    return message_styling.render(
                        body,
                        lambda raw: self._body_fragment(
                            raw, highlight_nick, geo_ref,
                            allow_media=allow_media,
                            inline_media=inline_media))
                except Exception:
                    pass
        return self._body_fragment(body, highlight_nick, geo_ref,
                                   allow_media=allow_media,
                                   inline_media=inline_media)

    def _body_fragment(self, raw: str, highlight_nick: str = "",
                       geo_ref: str = "",
                       allow_media: bool = True,
                       inline_media=None) -> str:
        """Escape plain text, then add clickable links and emoticons.

        Order matters: URLs are replaced with tokens first so emoticon codes
        (e.g. ``:/`` inside ``https://``) can't corrupt them, emoticons are
        substituted in the remaining text, then the <a> links are restored.
        """
        escaped = escape_html(raw)
        escaped = escaped.replace("\r\n", "\n").replace("\r", "\n")
        escaped = escaped.replace("\n", "<br>")
        tokenised, anchors = self._tokenize_urls(
            escaped, geo_ref, allow_media=allow_media,
            inline_media=inline_media)
        emotified = smile_to_html(
            tokenised, self._emoticon_skin,
            unicode_replace=self._unicode_smiley_replace)
        if highlight_nick and self._highlight_mode != "none":
            emotified = self._apply_highlight(emotified, highlight_nick)
        return restore_url_tokens(emotified, anchors)

    def _apply_highlight(self, text: str, nick: str) -> str:
        """Wrap case-insensitive *nick* mentions in styled <span> tags.

        A mention is bounded on both sides by a non-letter/non-digit (Unicode
        aware), so punctuation stays allowed ("rain:", "rain?") while
        substrings of longer words ("brain", "Ukraine") never match.
        """
        style = ""
        if self._highlight_mode in ("bold", "both"):
            style += "font-weight:bold;"
        if self._highlight_mode in ("color", "both"):
            style += "color:%s;" % self._highlight_color
        return mention_pattern(nick).sub(
            '<span style="%s">\\1</span>' % style.rstrip(";"), text)

    def _tokenize_urls(self, text: str, geo_ref: str = "",
                       allow_media: bool = True,
                       inline_media=None) -> tuple[str, list[str]]:
        from stanza_im.include.utils import tokenize_urls
        render = None
        if inline_media is not None:
            render = inline_media
        elif (allow_media and self._media is not None
                and self._media_mode != "none"):
            render = lambda url: self._media.markup(
                url, limit_mb=self._media_limit_mb)

        def geo_render(uri: str) -> str:
            if not geo_ref:
                return f'<a href="{uri}">{uri}</a>'
            from urllib.parse import quote
            href = "stanza:geo:%s/%s" % (quote(str(geo_ref), safe=""),
                                         quote(uri, safe=""))
            return f'<a class="stanza-geo" href="{href}">{uri}</a>'

        return tokenize_urls(text, render, geo_render)

    def _gallery_image_items(self, media_items, body: str = "",
                             media: dict | None = None) -> list[dict]:
        if self._media is None or self._media_mode == "none":
            return []
        if media_items is None:
            if not media and not str(body or ""):
                return []
            try:
                from stanza_im.include.media import media_items_for_body
                media_items = media_items_for_body(body, media)
            except Exception:  # noqa: BLE001
                return []
        out = []
        for item in media_items or []:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "")
            if not url:
                continue
            try:
                if self._media.previewable(url, item) != "image":
                    continue
            except Exception:  # noqa: BLE001
                continue
            out.append(item)
        return out

    @staticmethod
    def _gallery_href(url: str, index: int, gallery_ref: str = "") -> str:
        from urllib.parse import quote
        if gallery_ref:
            return "stanza:gallery:%s/%d" % (
                quote(str(gallery_ref), safe=""), index)
        return "stanza:view:image/%s" % quote(url, safe="")

    def _inline_image_html(self, item: dict, index: int, total: int,
                           gallery_ref: str = "") -> str | None:
        url = str(item.get("url") or "")
        href = escape_html(self._gallery_href(url, index, gallery_ref))
        if total > 1:
            name = escape_html(str(item.get("name") or ""))
            return (
                f'<a class="stanza-media stanza-inline-media '
                f'stanza-inline-chip" href="{href}" '
                f'data-gallery-index="{index}" '
                f'title="{name}">'
                f'<span class="stanza-inline-badge">\U0001f5bc '
                f'{index + 1}</span></a>')
        try:
            html = self._media.markup(
                url, item, limit_mb=self._media_limit_mb, fetch=True) or ""
        except Exception:  # noqa: BLE001
            return None
        if not html:
            return None
        if html.startswith("<a "):
            import re as _re
            html = _re.sub(
                r'^<a class="[^"]*" href="[^"]*"',
                f'<a class="stanza-media stanza-media-image '
                f'stanza-inline-media" href="{href}"', html, count=1)
            html = html.replace('class="stanza-media-thumb"',
                                'class="stanza-media-thumb stanza-inline-thumb"')
            html = _re.sub(
                r'(<img class="stanza-media-thumb stanza-inline-thumb" '
                r'data-media-url="[^"]*")\s+width="\d+"',
                r'\1', html, count=1)
        return html

    def _gallery_html(self, items: list[dict],
                      gallery_ref: str = "") -> str:
        import re as _re
        cells: list[str] = []
        for index, item in enumerate(items):
            url = str(item.get("url") or "")
            href = escape_html(self._gallery_href(url, index, gallery_ref))
            try:
                markup = self._media.markup(
                    url, item, limit_mb=self._media_limit_mb, fetch=True) or ""
            except Exception:  # noqa: BLE001
                markup = ""
            if markup.startswith("<a "):
                markup = _re.sub(
                    r'^<a class="[^"]*" href="[^"]*"',
                    f'<a class="stanza-media stanza-media-image" '
                    f'href="{href}" data-gallery-index="{index}"',
                    markup, count=1)
            cells.append(
                '<span class="stanza-gallery-item">%s'
                '<span class="stanza-gallery-index">%d</span></span>'
                % (markup, index + 1))
        return '<div class="stanza-gallery">%s</div>' % "".join(cells)

    def _media_card(self, media: dict) -> str:
        """HTML for a media message's auxiliary info (XEP-0385 SIMS).

        Renders the announced name/size line and, when the raw URL is not part
        of the visible body, the preview itself.
        """
        url = str(media.get("url") or "")
        name = str(media.get("name") or "")
        size = media_mod.human_size(media.get("size"))
        label = " \u00b7 ".join(part for part in (name, size) if part)
        html = ""
        if url and self._media is not None and self._media_mode != "none":
            html += self._media.markup(
                url, media, limit_mb=self._media_limit_mb) or ""
        if url and not html:
            safe = escape_html(url)
            html += f'<a href="{safe}">{safe}</a>'
        if label:
            html += ('<span class="stanza-file-meta">%s</span>'
                     % escape_html(label))
        html += self._media_description(media)
        if not html:
            return ""
        return '<span class="stanza-media-card">%s</span>' % html

    @staticmethod
    def _media_description(media: dict) -> str:
        """XEP-0066 ``<desc/>`` shown under a media preview."""
        description = str((media or {}).get("description") or "").strip()
        if not description:
            return ""
        return ('<span class="stanza-media-desc">%s</span>'
                % escape_html(description))

    @staticmethod
    def _media_body(body: str, media: dict) -> tuple[str, bool]:
        """Strip the XEP-0428 fallback range and report whether the URL stays.

        Returns ``(visible_body, url_visible)``; the URL is hidden from the
        text when it was only the fallback for the media block.
        """
        url = str(media.get("url") or "")
        text = body
        hide = media.get("hide_body")
        if hide:
            try:
                start, end = int(hide[0]), int(hide[1])
                end = min(end, len(text))
                if 0 <= start < end:
                    text = text[:start] + text[end:]
            except (TypeError, ValueError, IndexError):
                pass
        try:
            from stanza_im.include.media import strip_media_urls
            primary_visible = bool(url) and url in text
            text = strip_media_urls(
                text, media, keep=(url,) if primary_visible else ())
        except Exception:  # noqa: BLE001 - keep the primary-only fallback
            primary_visible = bool(url) and url in text
        return text, primary_visible

    def render_message(self, sender: str, body: str, timestamp: str,
                       direction: str, is_next: bool = False,
                       sender_color: str = "#000000",
                       user_icon_path: str = "", unstyled: bool = False,
                       mention: bool = False, edited: bool = False,
                       highlight_nick: str = "", geo_ref: str = "",
                       hats: list | None = None,
                       retracted: bool = False,
                       retract_marker: bool = False,
                       retract_reason: str = "",
                       retract_by: str = "",
                       reactions=None,
                       unread_marker: bool = False,
                       media: dict | None = None,
                       media_items: list[dict] | None = None,
                       gallery_ref: str = "",
                       encrypted: bool = False,
                       markup: dict | None = None,
                       quick_response: dict | None = None,
                       quick_response_active: bool = False,
                       quick_response_ref: str = "",
                       read_title: str = "",
                       delivered: bool = False) -> str:
        """Render a single message to HTML using the skin template.

        With *mention* the incoming sender name is wrapped in a clickable
        ``stanza:mention:`` link (MUC nickname mentions).  With *edited* a
        bold «✎» marker is appended right after the message phrase.  With
        *highlight_nick* case-insensitive mentions of that nick in the body
        are wrapped in a styled <span> (see :meth:`_apply_highlight`).  With
        *geo_ref* geo: URIs in the body become ``stanza:geo:`` links carrying
        the message id (used to live-update the map window on corrections).
        *hats* (XEP-0317) are rendered as coloured chips right of the nick.
        With *unread_marker* the "unread messages" separator is placed right
        above the message, so it opens the block that arrived unread.
        """
        key = direction
        if is_next:
            key += "_next"
        template = self._templates.get(key, self._templates.get(direction, "{body}"))
        media_html = ""
        body_text = body
        gallery_items = self._gallery_image_items(
            media_items, body, media) if not retracted else []
        body_html = None
        handled_media = False
        if gallery_items and not retracted:
            from stanza_im.include.media import strip_media_urls
            media_urls = []
            for item in gallery_items:
                for candidate in ([item.get("url"),
                                   item.get("resolved_url"),
                                   item.get("resolvedUrl")]
                                  + list(item.get("fallback_urls") or [])):
                    candidate = str(candidate or "")
                    if candidate and candidate not in media_urls:
                        media_urls.append(candidate)
            stripped = strip_media_urls(
                body,
                {"url": media_urls[0] if media_urls else "",
                 "fallback_urls": media_urls[1:]})
            has_text = bool(re.search(r"[^\W_]", stripped, re.UNICODE))
            has_spans = any(item.get("spans") for item in gallery_items)
            inline_mode = has_text and has_spans
            if inline_mode:
                by_url = {}
                for index, item in enumerate(gallery_items):
                    for candidate in ([item.get("url"),
                                       item.get("resolved_url"),
                                       item.get("resolvedUrl")]
                                      + list(item.get("fallback_urls") or [])):
                        candidate = str(candidate or "")
                        if candidate:
                            from html import unescape as _unescape
                            by_url[_unescape(candidate)] = (index, item)
                total = len(gallery_items)

                def inline_render(url, _by_url=by_url, _total=total):
                    from html import unescape as _unescape
                    found = _by_url.get(_unescape(str(url or "")))
                    if found is None:
                        if self._media is not None:
                            try:
                                return self._media.markup(
                                    url, limit_mb=self._media_limit_mb)
                            except Exception:  # noqa: BLE001
                                return None
                        return None
                    return self._inline_image_html(
                        found[1], found[0], _total, gallery_ref)

                if total > 1:
                    media_html = self._gallery_html(
                        gallery_items, gallery_ref)
                if media:
                    media_html += self._media_description(media)
                body_html = self._transform_body(
                    body, styled=not unstyled,
                    highlight_nick=highlight_nick, geo_ref=geo_ref,
                    markup=markup, inline_media=inline_render)
                handled_media = True
            elif len(gallery_items) > 1:
                body_text = stripped
                media_html = self._gallery_html(gallery_items, gallery_ref)
                media_html += self._media_description(media or {})
                handled_media = True
            elif (len(gallery_items) == 1
                  and not (media and str(media.get("url") or "")
                           == str(gallery_items[0].get("url") or ""))):
                body_text = stripped
                media_html = self._media_card(gallery_items[0])
                handled_media = True
        if media and not retracted and not handled_media:
            if self._media is not None and media.get("hashes"):
                self._media.register_hashes(str(media.get("url") or ""),
                                            media.get("hashes"))
            if markup:
                # XEP-0394 ranges index the body as received, so the media
                # fallback range must not be stripped (it would shift them).
                body_text = body
                url_visible = (bool(media.get("url"))
                               and str(media.get("url")) in body)
            else:
                body_text, url_visible = self._media_body(body, media)
            if url_visible:
                # The URL stays in the text and the normal linkifier previews
                # it; only the name/size line is added.
                name = str(media.get("name") or "")
                size = media_mod.human_size(media.get("size"))
                label = " \u00b7 ".join(p for p in (name, size) if p)
                if label:
                    media_html = ('<span class="stanza-file-meta">%s</span>'
                                  % escape_html(label))
                media_html += self._media_description(media)
            else:
                media_html = self._media_card(media)
        if body_html is None:
            body_html = self._transform_body(body_text, styled=not unstyled,
                                             highlight_nick=highlight_nick,
                                             geo_ref=geo_ref, markup=markup)
        if retracted:
            if retract_reason or retract_by:
                # XEP-0425: a moderator retracted the message.
                text = escape_html(tr("msg_retracted_moderated"))
                if retract_reason:
                    text += " \u2014 " + escape_html(
                        tr("msg_retracted_reason", reason=retract_reason))
                title = escape_html(retract_by or retract_reason)
                body_html = ('<span class="stanza-retracted-text" '
                             'style="color:#888;font-style:italic;" title="%s">'
                             '%s</span>' % (title, text))
            else:
                body_html = ('<span class="stanza-retracted-text" '
                             'style="color:#888;font-style:italic;">%s</span>'
                             % escape_html(tr("msg_retracted")))
        else:
            if edited:
                body_html += ('<span class="stanza-edited" style="color:#777;'
                              'font-size:16px;font-weight:bold;margin-left:4px;'
                              'cursor:help;" title="%s">\u270e</span>'
                              % escape_html(tr("msg_edited_tooltip")))
            if retract_marker:
                marker_tip = (tr("msg_retract_marker_reason_tooltip",
                                 reason=retract_reason)
                              if retract_reason
                              else tr("msg_retract_marker_tooltip"))
                body_html += ('<span class="stanza-retracted" style="color:#777;'
                              'font-size:16px;font-weight:bold;margin-left:4px;'
                              'cursor:help;" title="%s">\u2715</span>'
                              % escape_html(marker_tip))
        if encrypted and not retracted:
            body_html = ('<span class="stanza-lock" title="%s" '
                         'style="color:#2e9e5b;margin-right:4px;">'
                         '\U0001F512</span>' % escape_html(
                             tr("msg_encrypted_tooltip"))) + body_html
        if media_html:
            body_html += media_html
        if not retracted:
            body_html += _render_quick_buttons(
                quick_response, quick_response_ref, quick_response_active)

        sender_html = escape_html(sender)
        if mention and direction == "incoming" and sender:
            dst = "stanza:mention:" + quote(sender, safe="")
            sender_html = (f'<a class="mention" href="{dst}" '
                           f'title="{escape_html(tr("muc_mention_sender"))}">'
                           f'{sender_html}</a>')
        if (self._nick_font_family or self._nick_font_size_pt) \
                and 'class="sender' not in template:
            sender_html = f'<span class="sender">{sender_html}</span>'
        sender_html += self._render_hats(hats)

        time_html = timestamp
        marks = []
        if direction == "outgoing" and read_title:
            marks.append('<span class="read-receipt" title="%s">'
                         '\U0001F441</span>' % escape_html(read_title))
        if direction == "outgoing" and delivered:
            marks.append('<span class="delivery" title="%s">\u2713</span>'
                         % escape_html(tr("msg_delivered")))
        if marks:
            time_html += '<span class="receipt-row">%s</span>' % "".join(marks)
        html = template.replace("%sender%", sender_html) \
                       .replace("%message%", body_html) \
                       .replace("%time%", time_html) \
                       .replace("%senderColor%", sender_color) \
                       .replace("%userIconPath%", user_icon_path) \
                       .replace("%reply_title%", tr("chat_reply")) \
                       .replace("%react_title%", tr("chat_react")) \
                       .replace("%copy_label%", tr("chat_copy")) \
                       .replace("%delete_title%", tr("chat_delete"))
        if "{body}" in html:
            html = html.replace("{body}", body_html)
        if "<div class=\"stanza-reactions\"></div>" in html:
            html = html.replace(
                '<div class="stanza-reactions"></div>',
                '<div class="stanza-reactions">%s</div>' % _render_reactions_chips(reactions))
        if unread_marker:
            html = self.render_unread_marker() + html
        return html

    @staticmethod
    def render_unread_marker() -> str:
        """Render the "unread messages" separator.

        It is part of the message stream (not a control link), so it works in
        the WebEngine view and in the ``QTextBrowser`` fallback alike and needs
        no change in the chat skins.  The size is relative (``em``), so the
        label always stays one step below the chat text and follows both the
        chat font setting and the Ctrl+wheel zoom.
        """
        return (f'<div class="stanza-unread">{escape_html(tr("chat_unread_marker"))}</div>')

    @staticmethod
    def _render_hats(hats: list | None) -> str:
        """Render XEP-0317 hats as coloured chips right of the sender nick."""
        if not hats:
            return ""
        parts = []
        for hat in hats:
            title = str((hat or {}).get("title") or (hat or {}).get("uri") or "")
            if not title:
                continue
            hue = (hat or {}).get("hue")
            fg = hats_mod.hue_to_color(hue, 90.0, 32.0) if hue is not None else ""
            bg = hats_mod.hue_to_color(hue, 70.0, 88.0) if hue is not None else ""
            border = (hats_mod.hue_to_color(hue, 80.0, 72.0)
                      if hue is not None else "")
            style = ""
            if fg:
                style += f"color:{fg};"
            if bg:
                style += f"background:{bg};"
            if border:
                style += f"border:1px solid {border};"
            title_html = escape_html(title)
            parts.append(
                f'<span class="stanza-hat" style="{style}" '
                f'title="{title_html}">{title_html}</span>')
        return "".join(parts)

    def render_status(self, text: str, timestamp: str) -> str:
        """Render a status/system message."""
        if self._status_template:
            return self._status_template.replace("%message%", text) \
                                         .replace("%time%", timestamp)
        return f'<div class="status"><span class="time">{timestamp}</span> {text}</div>'

    def render_action(self, sender: str, body: str, timestamp: str) -> str:
        """Render a XEP-0245 ``/me`` action: "* <sender> <phrase>" in italics.

        The ``*`` and the sender name are plain text (never styled), while the
        phrase still passes through the standard fragment pipeline so links and
        emoticons inside it stay clickable.
        """
        phrase_html = self._body_fragment(body)
        return (f'<div class="stanza-action">'
                f'<span class="time">{timestamp}</span>'
                f' <span class="action">* {escape_html(sender)} {phrase_html}</span>'
                f'</div>')

    # XEP-0461 Message Replies ──────────────────────────────────────

    def render_reply(self, sender: str, snippet: str = "",
                     target_id: str = "") -> str:
        """Render a XEP-0461 reply-bar above the message body.

        With *target_id* the bar becomes a ``stanza:jump:`` link that the chat
        page turns into a scroll-to-message action (never a navigation).
        """
        label = tr("reply_in_reply_to", sender=sender or "…")
        esc_quote = escape_html(snippet or "")
        inner = (f'<span class="reply-arrow">\u21b0</span> '
                 f'<span class="reply-label">{escape_html(label)}</span>'
                 + (f' <span class="reply-quote">{esc_quote}</span>'
                    if snippet else ''))
        if target_id:
            href = "stanza:jump:" + quote(target_id, safe="")
            inner = (f'<a class="stanza-reply-jump" href="{href}" '
                     f'title="{escape_html(tr("reply_jump_tooltip"))}">'
                     f'{inner}</a>')
        return f'<div class="stanza-reply">{inner}</div>'

    def generate_page(self, messages: list[dict], base_url: str = "") -> str:
        """Generate a complete HTML page containing the given messages.

        Each message dict has keys: sender, body, time, direction, is_next.
        """
        css = self._css
        if self._current_variant_css:
            css += "\n" + self._current_variant_css

        body_parts = []
        for msg in messages:
            if msg.get("type") == "status":
                body_parts.append(self.render_status(msg["body"], msg["time"]))
            elif msg.get("type") == "action":
                body_parts.append(self.render_action(
                    msg.get("sender", ""), msg.get("body", ""),
                    msg.get("time", "")))
            else:
                body_parts.append(self.render_message(
                    sender=msg.get("sender", ""),
                    body=msg.get("body", ""),
                    timestamp=msg.get("time", ""),
                    direction=msg.get("direction", "incoming"),
                    is_next=msg.get("is_next", False),
                    sender_color=msg.get("sender_color", "#000000"),
                    user_icon_path=msg.get("user_icon_path", ""),
                    hats=msg.get("hats"),
                    quick_response=msg.get("quick_response"),
                    quick_response_active=msg.get("quick_response_active", False),
                    quick_response_ref=msg.get("quick_response_ref", ""),
                ))

        messages_html = "\n".join(body_parts)

        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>{css}</style>
<style>
body {{ margin: 0; padding: 4px; font-family: sans-serif; font-size: 13px; }}
#chat {{ display: flex; flex-direction: column; }}
.stanza-action {{ padding: 2px 8px; font-style: italic; color: #666; }}
.stanza-action .time {{ font-style: normal; font-size: 10px; color: #999; margin-right: 6px; }}
.stanza-action .action {{ font-style: italic; }}
.stanza-reply {{ padding: 3px 8px; font-size: 11px; color: #666;
                 border-left: 3px solid #bbb; background: rgba(0,0,0,.04); margin-bottom: 1px; }}
.stanza-reply .reply-label {{ font-weight: bold; }}
.stanza-reply .reply-quote {{ font-style: italic; color: #888; }}
.stanza-reply a.stanza-reply-jump {{ display: block; color: inherit;
                 text-decoration: none; cursor: pointer; }}
.stanza-reply a.stanza-reply-jump:hover .reply-label {{ text-decoration: underline; }}
.stanza-jump-highlight {{ animation: stanza-jump-flash 1.6s ease-out; }}
@keyframes stanza-jump-flash {{ 0% {{ background: rgba(255,214,0,.45); }}
                 100% {{ background: transparent; }} }}
.stanza-unread-flash {{ animation: stanza-unread-flash 1.6s ease-out; }}
@keyframes stanza-unread-flash {{ 0% {{ background: rgba(255,214,0,.45);
                 border-radius: 4px; }}
                 100% {{ background: transparent; }} }}
{_MEDIA_CSS}
{_HATS_CSS}
{_DELETE_CSS}
{_REACTION_CSS}
{_QUICK_RESPONSE_CSS}
{_UNREAD_CSS}
{self._font_override_css()}
</style>
</head>
<body>
<div id="chat">
{self._header}
{messages_html}
{self._footer}
<div id="stanza-typing-slot" class="typing-indicator"></div>
</div>
{_webchannel_script()}
</body>
</html>"""

    def generate_empty_page(self, base_url: str = "") -> str:
        """Generate an empty chat page."""
        css = self._css
        if self._current_variant_css:
            css += "\n" + self._current_variant_css
        return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>{css}</style>
<style>
body {{ margin: 0; padding: 4px; font-family: sans-serif; font-size: 13px; }}
#chat {{ display: flex; flex-direction: column; }}
.stanza-action {{ padding: 2px 8px; font-style: italic; color: #666; }}
.stanza-action .time {{ font-style: normal; font-size: 10px; color: #999; margin-right: 6px; }}
.stanza-action .action {{ font-style: italic; }}
.stanza-reply {{ padding: 3px 8px; font-size: 11px; color: #666;
                 border-left: 3px solid #bbb; background: rgba(0,0,0,.04); margin-bottom: 1px; }}
.stanza-reply .reply-label {{ font-weight: bold; }}
.stanza-reply .reply-quote {{ font-style: italic; color: #888; }}
.stanza-reply a.stanza-reply-jump {{ display: block; color: inherit;
                 text-decoration: none; cursor: pointer; }}
.stanza-reply a.stanza-reply-jump:hover .reply-label {{ text-decoration: underline; }}
.stanza-jump-highlight {{ animation: stanza-jump-flash 1.6s ease-out; }}
@keyframes stanza-jump-flash {{ 0% {{ background: rgba(255,214,0,.45); }}
                 100% {{ background: transparent; }} }}
.stanza-unread-flash {{ animation: stanza-unread-flash 1.6s ease-out; }}
@keyframes stanza-unread-flash {{ 0% {{ background: rgba(255,214,0,.45);
                 border-radius: 4px; }}
                 100% {{ background: transparent; }} }}
{_MEDIA_CSS}
{_HATS_CSS}
{_DELETE_CSS}
{_REACTION_CSS}
{_QUICK_RESPONSE_CSS}
{_UNREAD_CSS}
{self._font_override_css()}
</style>
</head>
<body>
<div id="chat">
{self._header}
{self._footer}
<div id="stanza-typing-slot" class="typing-indicator"></div>
</div>
{_webchannel_script()}
</body>
</html>"""
