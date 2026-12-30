# SPEC.md — Stanza IM Specification

## 1. Overview

Stanza IM is a desktop XMPP/Jabber client for Linux, inspired by the original
Jabbim (2007-2012). It provides a classic two-panel IM experience: a roster
(contact list) panel on the left, and a tabbed chat area on the right.

**Target platform**: Linux (Debian 12+, Ubuntu 22.04+)
**Stack**: Python 3.10+, PyQt6, PyQt6-WebEngine, slixmpp, qasync, defusedxml

## 2. Launch

```bash
python main.py           # from project root
python -m stanza_im      # as module
```

Entry point: `main.py` → `stanza_im.app.run()` → creates QApplication + qasync
event loop (`qasync.QEventLoop`), creates MainWindow, enters loop. `Ctrl+C` is
handled with `loop.add_signal_handler(SIGINT, …)` → `MainWindow._quit` (graceful
shutdown; a second Ctrl+C forces `os._exit(130)`), so no `KeyboardInterrupt`
escapes the Qt loop. Command-line diagnostics: `-m`/`-mm` for periodic memory
statistics and `-C`/`-CC` for process/thread CPU statistics (the latter also
lists child processes with `-CC`); both use a one-second first sample and a
60-second cadence.

**Startup stays light**: the OMEMO availability probe runs in a background
daemon thread (`app.py`); `plugins.attention` avoids importing `core.client`
(so plugin discovery never pulls aiortc); and QtWebEngine is imported lazily
(`chat_widget` on first chat view, `main_window` on first media viewer), with
`stanza_im/__init__.py` setting `Qt.AA_ShareOpenGLContexts` before the
`QApplication` and `ui/url_schemes.ensure_registered()` handling the
`stanza`/`mam`/`xmpp` schemes. `constants.webengine_available()` is a pure
`find_spec` probe. `tests/test_startup.py` guards this.

## 3. File Structure

```
stanza_im/
├── app.py              — QApplication + qasync event loop
├── single_instance.py  — per-user QLocalServer forwarding
├── core/
│   ├── client.py       — XMPP client wrapper (slixmpp), TLS/proxy/SM/CSI
│   ├── storage.py      — Config (TOML) + JSONL chat history (XDG)
│   ├── history.py      — SQLite chat-history access (day/summary + async wrappers)
│   ├── chat_render_cache.py — persistent prepared chat HTML (100 chats / 64 MiB)
│   ├── known_contacts.py — persisted JID → name/groups/conference registry
│   ├── muc_info.py     — cached MUC disco name (2 d) + features (1 d)
│   ├── omemo_aliases.py — XEP-0384 device-name aliases (private PEP node)
│   ├── notification_priorities.py — per-contact priority (private PEP node)
│   ├── private_pep.py  — raw private-PEP publish helper (XML publish-options)
│   ├── unread_state.py — persisted per-chat read state (unread/mentions/anchor)
│   ├── sync_state.py   — account-wide XEP-0313 MAM catch-up cursor
│   ├── profiles.py     — account registry + per-profile data dirs (JSON)
│   ├── vcard_cache.py  — vCard avatar download/cache coordination
│   ├── discovery.py    — XEP-0065 proxy + STUN/TURN SRV discovery/cache
│   ├── privacy.py      — XEP-0016 privacy-list parse/build helpers
│   ├── server_features.py — server disco/stream capability report (XEP list)
│   ├── memstats.py     — memory stats (CLI -m/-mm; smaps, descendants, gc;
│   │                      deep every 5th report, growth diff, adaptive trim)
│   └── cpustats.py     — per-thread/per-child CPU stats (CLI -C/-CC)
├── ui/
│   ├── main_window.py  — Main window (3-page stack), actions and menus
│   ├── login_widget.py — Login form + config prefill/save + profile selector
│   ├── profiles_dialog.py — application profile manager (create/apply/delete)
│   ├── profile_source_dialog.py — existing-account vs register-new choice
│   ├── existing_account_dialog.py — existing-account credentials/connection form
│   ├── roster_widget.py— Custom-painted contact list
│   ├── roster_style.py — QPainter rendering strategy
│   ├── resource_tree.py — Shared per-resource client-block HTML
│   ├── chat_window.py  — Tab container for conversations
│   ├── chat_widget.py  — Single chat tab (header + view + input)
│   ├── chat_render_prepare.py — headless prepared HTML renderer/warmup
│   ├── chat_view.py    — QWebEngineView + JS bridge (QTextBrowser fallback)
│   ├── chat_view_qml.py — Experimental QML/QQuickWidget message view
│   ├── chat_message_model.py — QML virtualized message model
│   ├── chat_qml_bridge.py — QML → ChatView signal bridge
│   ├── chat_themes.py  — Adium-style HTML generator
│   ├── theme.py        — palette/contrast helpers (light & dark Qt themes)
│   ├── nick_colors.py  — Session MUC nickname → color allocation
│   ├── network_quality.py — Signal-bar network-quality icon painter
│   ├── font_zoom.py    — Ctrl+wheel font-size helper (input/roster/MUC list)
│   ├── resize_handle.py — thin draggable bar resizing a field (input/results)
│   ├── preferences.py  — Settings dialog (icon navigation, nested tabs, lazily built pages)
│   ├── spellcheck.py — optional enchant service + red spell-check highlighter
│   ├── spellcheck_dialog.py — spell-check language picker
│   ├── media_preview.py — Inline image/audio/video previews
│   ├── media_meta.py — background video thumbnails + media duration
│   ├── media_viewer.py — Fullscreen image/video/audio viewer (Ctrl+wheel zoom, Download/Copy/Share overlay)
│   ├── map_widget.py   — In-app map window (OSM tiles, geo: URIs, live track)
│   ├── emoji_picker_dialog.py — XEP-0444 reaction picker (search/categories/recent)
│   ├── omemo_devices_dialog.py — XEP-0384 device/trust manager
│   ├── omemo_popup.py  — chat shield quick device trust/rename popup
│   ├── qr_dialog.py    — resizable QR code dialog (cached matrix)
│   ├── reactions_list_dialog.py — XEP-0444 full reaction list ("+k" chip)
│   ├── upload_dialog.py — HTTP upload / P2P progress dialog
│   ├── image_send_dialog.py — Ctrl+V single-image preview/caption sender
│   ├── incoming_file_dialog.py — Incoming Jingle file-offer confirmation
│   ├── call_window.py  — Incoming call prompt, active call + Muji window
│   ├── device_test.py  — Devices self-tests (mic meter/tone/camera)
│   ├── conference_dialog.py — Join + XEP-0030 conference browser
│   ├── bookmark_dialog.py — Conference bookmark create/edit dialog
│   ├── muc_config_dialog.py — XEP-0045 room management (affiliations + config)
│   ├── hats_dialog.py       — XEP-0317 hats tab + create/assign/unassign dialogs
│   ├── service_browser.py   — XEP-0030 service discovery browser
│   ├── service_info_dialog.py — service info (version/stats/caps/contacts)
│   ├── certificate_dialog.py — Server TLS certificate details dialog
│   ├── certificate_error_dialog.py — Certificate warning + once/always choice
│   ├── history_manager.py   — Per-contact history browser (text + media tabs)
│   ├── history_media.py     — Month-grouped media calendar grid
│   ├── vcard_dialog.py, search_dialog.py, registration_dialog.py,
│   ├── client_features_dialog.py — peer client caps viewer (vCard resource click),
│   ├── adhoc_dialog.py, add_contact_dialog.py, data_form_widget.py, captcha_dialog.py
│   ├── account_registration_dialog.py — XEP-0077 account creation wizard
│   ├── invite_dialog.py — XEP-0401 invitation creation + QR/copy
│   ├── easy_onboarding_dialog.py — redeem/login/register onboarding
│   ├── registration_result_dialog.py — created-account summary (apply/copy)
│   ├── connection_info_dialog.py — Live connection details dialog
│   ├── server_info_dialog.py — Server capability report (XEP support)
│   ├── cache_dialog.py       — Cache sizes and per-cache clearing (Help)
│   ├── privacy_lists_dialog.py — XEP-0016 privacy-list manager
│   ├── privacy_rule_dialog.py — XEP-0016 rule add/edit dialog
│   ├── blocked_contacts_dialog.py — XEP-0191 blocklist editor
│   ├── report_dialog.py     — XEP-0377 spam/abuse report dialog
│   ├── xml_console.py       — Raw XML console (filtered, coloured)
│   ├── pep_manager_dialog.py — PEP node manager (list/open/config/delete)
│   ├── plugin_manager_dialog.py — plugin enable/disable tree (Actions → Plugins)
│   ├── notes_widget.py      — Notes plugin tab (XEP-0049 private storage)
│   ├── notes_dialog.py      — Note create/edit dialog
│   ├── zoom_list.py         — List with Ctrl+wheel zoom + empty-click deselect
│   ├── tray.py         — System tray icon
│   ├── sounds.py       — Sound-effect player (QSoundEffect, optional)
│   ├── url_schemes.py  — stanza/mam/xmpp QWebEngine scheme registration
│   ├── icons.py        — LRU icon cache
│   └── jid_edit.py     — JID inputs (paste normalisation, room split)
├── xmpp/               — Protocol helpers (message_styling.py = XEP-0393 parser,
│                          message_markup.py = XEP-0394 parser/renderer,
│                          jingle.py = XEP-0234/0260/0261 file transfer,
│                          jet.py = XEP-0391/0396 encrypted transports,
│                          jingle_rtp.py = XEP-0167/0176 A/V calls,
│                          jmi.py = XEP-0353 Jingle Message Initiation,
│                          muji.py = XEP-0272 conferences,
│                          media.py = aiortc media engine,
│                          bytestream.py = SOCKS5 bytestream transport,
│                          socks5.py = dependency-free SOCKS5 CONNECT,
│                          omemo/ = XEP-0384 (availability/storage/plugin/manager/SCE/QR))
├── i18n/               — Translation dicts (en.py, ru.py, uk.py)
├── include/            — Constants (XDG paths), enumerators, pep payloads, utilities, geo (RFC 5870), hats (XEP-0317/0392), clients (XEP-0115 caps→icon), images (shared byte/file validation), sounds (theme parsing), emoji (XEP-0444 catalogue), routing (default-route ICE source selection)
└── plugins/            — Plugin registry (__init__.py) + bundled plugins
                          (notes/ = XEP-0049 tagged notes;
                           attention/ = XEP-0224 attention requests; each with
                           <name>/strings/ = the plugin's own en/ru/uk UI strings)
```

Root-level documents: `README.md` (overview), `FEATURES.md` (user-facing feature
list), `AGENTS.md` (architecture), `SPEC.md` (this file), `XEPs.md` (supported
extensions), `CHECKLIST.md` (XEP-0479 compliance) and `doap.xml` (XEP-0453
project description, generated by `tools/build_doap.py` from `XEPs.md`).
`docs/namespaces/` holds wire specifications for non-XEP namespaces used by
Stanza IM.

Additional dialogs include `ui/preferences.py`, `ui/add_contact_dialog.py`
and `ui/conference_dialog.py`. The add-contact dialog keeps the "Service ID
translator" compact (description over a prompt + a fixed-size "Get XMPP address"
button) and gives the Jabber ID and Nickname fields 16px icon buttons: a vCard
button (`v-card-48.svg`, `chat_vcard`) that opens the entered address's profile, and
a fill-nickname button (`nick-fill.svg`, `add_contact_fill_nick`) that fills the
nickname from the vCard (`nickname`, else `fn`, else the JID localpart). The
service-selector loop names its variable `gateway_name`, so the last transport
label cannot overwrite the constructor's `name`/`invite_name` nickname.
Conference discovery uses XEP-0030; used
conference servers are stored in `connection.conference_servers`. XEP-0048
bookmark names are preserved and used in the Bookmarks tab with a localpart
fallback.
Esc first clears the active tab's search field (roster, bookmarks, events,
notes/plugin); a second Esc hides the main window.
The roster window is a tabbed host (`MainWindow._build_roster_tabs`): an
icon-only `QTabBar` (tooltip = purpose) over a `QStackedWidget` — **Contacts**
(existing roster content; icon `system-users.png`; active at startup), **Bookmarks**
(icon `bookmarks.svg`; a search field plus a list of the conference bookmarks showing
the name only, JID in the tooltip; double click joins, right-click menu
Join / Edit / Share (`xmpp:<room>?join` via the share dialog) / Auto-join /
Remove; a toolbar of four wide (2:1) icon-only
buttons Join / Create / Edit / Remove below the list, sized like the roster
status bar (same height, full width), with Join/Edit/Remove enabled only for a
selected bookmark; Create and Edit open
`ui/bookmark_dialog.py::BookmarkDialog` (room + free-text server);
removal always confirms; replaces the
old menu; Ctrl+wheel font zoom and click-on-empty clears the selection) and
**Events** (icon `event`; a search field and a list of system/subscription
events fed by `MainWindow._push_system_event`, plus a smooth tab-icon blink;
new entries accumulate newest first — `_insert_event_item` clears the
placeholder and inserts each system event, subscription/voice request and
transport invite at index 0, shifting older rows down; the `events_empty`
placeholder carries a `UserRole` marker and is removed by scanning for it) and **Transports**
(icon `transports.png`; only transports the user explicitly added and that a
`disco#info` probe identified as gateways, cached per profile in
`transports.json` and loaded before the roster so a gateway never flashes in the
Contacts roster, rendered by a second `RosterWidget`; an unknown JID without `@`
starts in «Не в списке», never in Transports, and an incoming message or plain
roster refresh never classifies it; «Добавить в список» adds it to the roster,
shows it immediately in the virtual «Сервер» group and starts one background
probe: gateway moves it to `_transport_jids` and `transports.json`, while any
other answer (or a failure) leaves it in «Сервер», whose JIDs are persisted in
`servers.json`). The tab has a bookmarks-style
fixed-height toolbar of wide 2:1
icon-only buttons — Connect/Disconnect (`connected.svg`/`disconnected.svg`, a
diagonal chain intact vs. with the middle link broken, showing the current
state), Commands, Remove — enabled only while a transport is selected and cleared
by the `RosterWidget.selection_changed` signal, plus a transport context menu —
directed presence, vCard, chat, history, rename, subscription, ad-hoc,
«Добавить контакт через этот транспорт», remove with confirmation;
`_on_presence_changed` keeps the row/button live).
In the `separate` layout
Ctrl+PgUp/PgDn cycles the roster tabs while the main window is active; in
`unified` the chat owns the shortcut.
Bookmarks are stored with **XEP-0402 PEP Native Bookmarks**
(`urn:xmpp:bookmarks:1`; item id = room JID, `<conference>` payload,
publish-options whitelist/persist/max/send-last-never). `list_bookmarks`
migrates legacy XEP-0048 entries into the node; `save_bookmark`/`remove_bookmark`
publish/retract items and, unless the server announces
`urn:xmpp:bookmarks:1#compat`/`#compat-pep`, keep the legacy XEP-0048 storage
(XEP-0223 pubsub or XEP-0049 private XML) in sync. The `+notify` node updates
refresh the Bookmarks tab and auto-join/leave the affected rooms.
The conference browser consumes room names and metadata directly from
`disco#items`; it does not probe every room individually. Contact and room
vCard dialogs are opened asynchronously without nested modal event loops; the
info dialog is **non-modal** (`setModal(False)` + `show()`) so its address can
be copied from another window, and the tab widget stretches to the header. In
general, dialogs with editable fields or copyable data are shown modeless via
`ui/dialogs.py::show_modeless(dialog, on_finished)` (accept/reject logic in the
`finished` slot); only confirmations, checkbox-only selectors and immediate
prompts stay modal.
`VCardInfoDialog` has a "Обновить"/"Refresh" button (`refresh_requested` →
`MainWindow._refresh_vcard` → `get_vcard(force=True)`); the refreshed vCard
updates the open window's header and field labels in place (`update_card`, no
content rebuild and no tab switch) rather than opening another, and
`probe_entity` (now a client **ping** only) is re-issued so the Status tab
refreshes too (`update_status` merges values without changing the active tab).
The header photo is clickable (`_ClickablePhoto`, pointing-hand cursor and
`vcard_open_photo` tooltip) when the card has a validated cached original
(`avatar_path`): a click or Enter emits `photo_requested(path)`;
`update_card` retargets or disables it in place. `MainWindow.
_on_vcard_photo_requested` converts the path to a `file://` URL and opens it
with `_on_media_view_requested(..., local_source=True)`.
The Status tab shows per-resource client blocks
(`ui/resource_tree.py::resource_tree_html`, one `<table>` for all resources — no
blank line between them — status icon before the name, the live local time on
its own row, the client line «Клиент: name version / OS» and «Статус: message»,
all aligned under the name) in a **«Клиенты:»** row (label left, top-aligned,
tree right) built by `MainWindow._vcard_status`; a MUC participant opened from
the room (`_show_muc_participant_profile` → `_vcard_muc_ctx`) shows the single
occupant, a 1:1 contact shows `contact.resources`. In the vCard each resource's
status icon and name are links (`stanza-features:<full JID>`): clicking one
opens the non-modal `ClientFeaturesDialog` with the client's XEP-0115 features,
identities and raw `disco#info` XML (a hidden debugging aid; the roster tooltip
has no links). The old per-entity
«Клиент»/«Версия клиента»/«ОС»/«Время клиента» rows are gone (they live only in
the tree, per resource); `ping` is the single entity row. The dialog opens with
headroom (700×550 clamped) and every tab page is wrapped in a `QScrollArea` so
long wrapped text is never clipped; the tree fills in as each resource answers
(`contact_client_updated`), and the "Refresh" button re-requests the versions
(`probe_resource_versions`); a lookup that resolves nothing drops its JID from
the once-per-session guard so a later presence retries, and
`JabberClient.ensure_contact_version` re-requests the resources still missing
client/time when a roster tooltip is built. «Визитка обновлена» is formatted as
local `YYYY-MM-DD HH:MM:SS`.
`_refresh_vcard` registers the JID in `_vcard_refreshing` (not the
"open a new dialog" `_pending_profile`) so the result updates the visible
window; `_find_open_vcard` matches by bare JID to tolerate a bare/full-JID key
mismatch. Only the Close button accepts the dialog (`QDialogButtonBox.clicked`
fires for every button, so Refresh/Edit must not close the window).
Appearance settings support independent ordinary-chat and conference theme
variants, arranged in the «Темы», «Ростер», «Конференции», «Шрифты», «Цвет» and
«Разное» tabs («Разное» holds the media-preview size, the preview cache
TTL/limit, the MUC mention highlight mode and the unread-indicator toggle;
«Ростер» toggles avatars/activity/mood/client in the roster; «Конференции»
toggles the MUC participant avatars/client icons). The Preferences dialog also
has a **«Reset to defaults»** gear button (`reset-defaults.svg`) to the left of
Ok/Apply/Cancel that resets the current tab's controls to the first-run values
(`Config.defaults()`), applied on Ok/Apply like any edit.
Emoticon sets are discovered from cfg files under
`resources/emoticons`, and the settings dialog previews up to ten images from
the selected set. Because one image usually has several text aliases (`:)` and
`:-)`), the preview list and the chat smiley picker are keyed by the **file**
(one row per distinct image; `include.emoticons._file_codes` keeps the longest
alias), while message rendering still replaces every alias. The selector also
offers a `unicode` pseudo-skin (`include.emoticons.UNICODE_SKIN`): it has no
``smileys*.cfg`` set (every lookup is empty) and the chat smiley button reuses
the XEP-0444 reaction picker instead. Its last entry is «Без смайликов»
(`include.emoticons.NO_SKIN = "none"`), a localized pseudo-skin that turns
smiley rendering off entirely (no images, no unicode; the smiley button is a
no-op); the legacy `none/smileys.cfg` id is normalized to it by
`normalize_skin`, and `get_set` never falls back to the default set for it.
With `appearance.emoticon_unicode_replace`
(default on) `smile_to_html` substitutes the text codes with unicode emoji from
`include.emoticons.unicode_map()` (derived from the `default` theme's image
semantics); the emoji are drawn with the platform font (no chat-font override).
A code converts only when not adjacent to a letter/digit (any script), in both
the unicode and the image substitution (`_boundary_ok`/`_sub_guarded`).
The service browser tree supports Ctrl+wheel: its font, header and icons scale
together (the action buttons stay fixed), the size is persisted in
`appearance.service_browser_font_size` and the family/size can also be edited in
Preferences → Appearance → «Шрифты». The service browser uses XEP-0030 discovery, groups identities by category and
builds the tree fully lazily with no eager discovery: a node renders its direct
children "as is" from a single `disco#items` request (with the parent's `node`
attribute forwarded, so node-scoped gateways/services resolve fully), every
service item shows a tentative expand arrow immediately, and expanding or
clicking a node issues its own `disco#items` before the branch contents are
drawn — nodes that return no children lose their arrow. Deep items inherit the
parent's icon; only the top level is classified via `disco#info` to drive the
category grouping. An item carrying a `node` attribute (the server's
administration nodes) is grouped into the «Управление» section (icon
`gtk-preferences.png`) and expands into its nested `disco#items(node)` children
on a double click; a category with no items is hidden entirely. Items that
repeat their own parent (`jid`+`node`) are dropped to avoid self-referencing
loops.
`Автообзор` recursively browses the whole tree with a bounded depth. Used
servers are stored in `connection.service_servers`. Double-clicking a
conference pre-fills both room and server in the join dialog, which completes
the standard join flow (server persistence and bookmark support); the join
assembles `room@server` (`MainWindow._join_muc(..., server=)`) when the room
carries no `@`, so a bare localpart never reaches the XMPP layer as a JID.
The Actions menu's first item «Создать конференцию»
(`ui/create_conference_dialog.py`) collects the room address (required, the
part before «@»), an optional name and the server (required, defaulted to
`client.discover_conference_service()`), plus the initial settings «Постоянная»
/ «Невидимая» / «Для своих» / «Анонимная» and four presets that set only what
the scenario requires (Публичная — anonymous on, invisible/members off / Звонки
— only non-anonymous, which Muji needs; membership and invisibility stay the
user's choice / OMEMO — non-anonymous + members-only / Частная — invisible +
members-only, anonymous off).  The room is joined and configured **only when the
join created it** (XEP-0045 status `201` in
`presence['muc']['status_codes']`, propagated via the `muc_joined` event):
`client.muc_creation_values(opts)` maps the options to
`muc#roomconfig_persistentroom` / `_publicroom` (negated «Невидимая») /
`_membersonly` / `_whois` (`moderators` when «Анонимная», else `anyone`) /
`_roomname`, submitted with `client.muc_set_config`.  All values are strings
(`"1"`/`"0"` for booleans — slixmpp serialises fields with str methods, an int
raised `'int' object has no attribute 'replace'`; `muc_set_config` also calls
`str()` on non-str values).  A pre-existing room is left untouched.
[`tests/test_create_conference.py`]
Emoticon
replacement uses one non-overlapping match pass so generated image HTML is not
processed again as text. Chat avatar images are tagged `class="avatar"` so
avatar updates never overwrite emoticon images inside a message.

## 4. Configuration & Persistence

Follows the XDG Base Directory spec. All files created with **0600** perms.
Qt's own cache/runtime paths use the same `stanza-im` application name; the
human-readable display name is set separately with `setApplicationDisplayName`.

| Path | Location |
|------|----------|
| Config (TOML) | `$XDG_CONFIG_HOME/stanza-im/config.toml` |
| Profiles (JSON) | `$XDG_CONFIG_HOME/stanza-im/profiles.json` |
| Per-profile data | `$XDG_DATA_HOME/stanza-im/<jid>/` |
| Chat history (JSONL) | `$XDG_DATA_HOME/stanza-im/<jid>/history/<bare-jid>.jsonl` |
| Chat history (SQLite) | `$XDG_DATA_HOME/stanza-im/<jid>/history/` |
| Unread counters | `$XDG_DATA_HOME/stanza-im/<jid>/unread.json` |
| Account MAM cursor | `$XDG_DATA_HOME/stanza-im/<jid>/sync_state.json` (0600) |
| Roster cache | `$XDG_DATA_HOME/stanza-im/<jid>/roster/<account>.json` |
| Known contacts | `$XDG_DATA_HOME/stanza-im/<jid>/known_contacts.json` |
| MUC name/features | `$XDG_DATA_HOME/stanza-im/<jid>/muc_info.json` (name 2 days, features 1 day) |
| Notification priorities | `$XDG_DATA_HOME/stanza-im/<jid>/notification_priorities.json` |
| Classified transports | `$XDG_DATA_HOME/stanza-im/<jid>/transports.json` |
| Explicitly added servers | `$XDG_DATA_HOME/stanza-im/<jid>/servers.json` |
| Client PARS invitation tokens | `$XDG_DATA_HOME/stanza-im/<jid>/pars_tokens.json` (one use, seven days) |
| OMEMO keys | `$XDG_DATA_HOME/stanza-im/<jid>/omemo.json` (0600) |
| Cache (shared) | `$XDG_CACHE_HOME/stanza-im/` |
| Prepared chat windows | `$XDG_CACHE_HOME/stanza-im/chat-render.sqlite3` (100 chats / 64 MiB, zlib, LRU) |
| Discovery cache | `$XDG_CACHE_HOME/stanza-im/discovery.json` |

- Config uses nested tables: `config.ui.auto_connect`, `config.account.password`, ...
- `config_version` (currently `1`) gates one-time migrations; version 1 replaces the old forced-light roster/chat colour defaults with the system palette.
- Password stored **plaintext** (explicit user decision); file permissions 0600
- The TOML writer serialises scalars with `json.dumps(..., ensure_ascii=False)`;
  since the file is UTF-8, non-BMP characters (emoji in `emoji.recent`) are
  literal — `ensure_ascii=True` would emit single-surrogate escapes (`\ud83d`)
  that TOML parsers reject.
- History appended line-by-line as JSON, one file per bare JID
- **Per-profile data**: every account keeps its history, roster cache, unread
  counters, account MAM cursor, known-contacts registry, notification priorities
  and classified transports under `$XDG_DATA_HOME/stanza-im/<jid>/`;
  `core/profiles.set_active(jid)` re-bases those stores and closes the pooled
  history connections. The `CACHE_DIR` stores (avatars, media, tiles, discovery,
  vCard cache) are shared. With no profile selected the unscoped `DATA_DIR`
  layout is used (tests, before the first login).
- **Profiles** (`profiles.json`): one entry per account (Jabber ID) with its
  password (`save_password` controls whether it is stored at all), host/port
  override, `tls_mode`/`starttls_mode` and proxy settings. The active account's
  values also live in `config.toml`; the manager writes a profile back to the
  config when applied (see §11 Profiles).

### 4.1 Connection Settings (`connection.*`)

| Key | Default | Meaning |
|-----|---------|---------|
| `resource_mode` | `hostname` | Resource: machine hostname, or `manual` → `resource` |
| `resource` | `jabbim` | Manual resource string (when `resource_mode=manual`) |
| `priority_mode` | `status` | Priority from the presence show, or `manual` → `priority` |
| `priority` | `50` | Manual priority (0..127) |
| `override_host` / `host` / `port` | off / — / 5222 | Skip SRV and connect to an explicit host:port |
| `proxy_mode` | `none` | Account connection proxy: `none` or `socks5` |
| `proxy_host` / `proxy_port` | — / 0 | SOCKS5 proxy address (used when `proxy_mode=socks5`) |
| `tls_mode` | `prefer` | `direct` (TLS only) / `prefer` (direct TLS then fallback) / `normal` |
| `starttls_mode` | `always` | `always` / `opportunistic` / `never` (ignored for `tls_mode=direct`) |
| `allow_invalid_cert` | `false` | Profile-level: skip TLS certificate verification (advanced, red warning); a failed certificate otherwise opens a prompt with once/always/cancel |
| `keepalive` | `true` | Send whitespace keep-alive packets |
| `stream_management` | `true` | XEP-0198 resumption/acks |
| `csi` | `true` | XEP-0352 active/inactive |
| `csi_keep_active_for_typing_osd` | `false` | Keep the client active while `notifications.osd_typing` (and `osd_enabled`) are on, so servers do not buffer typing chat states |
| `pep_sweep_interval` | `0` | Periodic XEP-0080/0107/0108/0118 sweep (s); `0` = off. Preferences presents a selector: Off / 30 s / 1 min / 2 min / 5 min |
| `message_carbons` | `true` | XEP-0280 |
| `connection.offline_on_suspend` | `true` | Send an `unavailable` presence (status «Компьютер перешел в спящий режим») right before the computer sleeps and restore the pre-sleep status on wake. `ui/suspend_monitor.py` listens to logind `PrepareForSleep` (UPower `Sleeping` fallback); the restore is deferred until the transport is live, and queued presence is dropped after a disconnect; Preferences → Connection. |
| `file_proxy_mode` / `file_proxy_manual` | `auto` / — | XEP-0065 file proxy (JID) |
| `stun_turn_mode` / `stun_turn_manual` | `auto` / — | STUN/TURN (host:port list) |
| `conference_servers` / `service_servers` | `[]` | Used discovery servers |

### 4.2 Appearance, Chat & Status Settings (`appearance.*`, `chat.*`, `status.*`)

| Key | Default | Meaning |
|-----|---------|---------|
| `chat.text_scale` | `1.0` | Chat text zoom factor; clamped to 0.5–3.0 (50–300 %). Ctrl+wheel in the chat view and the Preferences → Appearance → Fonts slider share this value; reopened 1:1 and MUC tabs re-apply it via `ChatWidget.set_text_scale`. When the WebEngine page owns focus, Chromium consumes Ctrl+wheel, so the factor is also followed by polling `QWebEngineView.zoomFactor()` in the 250 ms scroll poll (Qt 6 has no `zoomFactorChanged` signal) and saved the same way. |
| `chat.open_incoming_tab` | `except_low` | Auto-open a tab for an incoming 1:1/PM message: `always` / `except_low` (default; no tab for low-priority contacts) / `never`. The message is stored and counted regardless; an existing tab always receives it. |
| `chat.idle_unload_minutes` | `10` | Unload the WebEngine page of cold tabs after this many idle minutes (`0` = off). `MainWindow._maybe_suspend_tabs` and `_suspend_hidden_tabs` keep the current and previous tab and skip any tab with an unread message; `ChatWidget.suspend`/`resume` free and rebuild the WebEngine view (`_NullView` stand-in in between). QML tabs use the one shared `ChatWindow` scene instead and are not unloaded per tab. |
| `chat.renderer` | `webengine` | Message renderer: `webengine` (current) or `qml` (experimental QQuickWidget); selector on Preferences → Stanza IM → Performance, where the WebEngine controls are disabled with a note while QML is selected. Applied after a restart (like `webengine_mode`); choosing `qml` disables WebEngine everywhere before Qt starts and snapshots the active renderer so a live change affects no open/new tab until restart. The QML backend has a virtualized message model and keeps the WebEngine/ChatView API contract; a QML creation failure falls back to the plain text view. It mirrors WebEngine typography, renders normal rows with a lightweight `Text` body and instantiates a lazy `TextEdit` only for the sender/timestamp/reply-quote/body segments covered by the actual selection bounds or pending click (offscreen selection uses the model text; a plain click never activates editors and does not replace the visible text of other rows); it tracks a shared anchor/focus `(row, segment, character)` selection across messages, measures delegate height from `Text.implicitHeight` (not volatile `TextEdit.contentHeight`), renders `/me` action rows, local cached thumbnails and a vertical scrollbar, and pins the bottom to the actual last delegate (`lastItemBottomPx`) rather than the estimated `contentHeight`: `_settleBottom` retries a bounded number of event-loop turns until the last delegate is realised, `lastItemReady` gates every bottom/scroll-fraction decision, and a temporary footer pad covers a short estimate (computed from `contentHeight - _bottomPad`, with `_padChanging` suppressing pin restarts so it cannot oscillate); a content-height change at the real bottom (including the settle's own `forceLayout`) and a wheel at the real bottom do not start another layout, so the settle cannot loop, while real last-delegate growth and new messages still pin; after an older-history prepend a last delegate ending above the viewport is stale even with a positive bottom, so reaching the estimated end revalidates it with `forceLayout`/`_scrollToLastItem` instead of leaving blank space below the newest message; histories up to 2000 rows are fully materialized (`materializeBuffer` 1 000 000 px), so the variable-height estimate and bottom scrollbar stay exact; only larger histories use the bounded 1200–2000 px cache, and the jump button hides as soon as the QML view is at the real bottom; a wheel/scrollbar held at the bottom reports it once, wheel-up and wheel-down both use the effective range (`_rangeBottom()`: `_scrollExtent` capped by a ready `lastItemBottomPx`) like the scrollbar (`lastItemBottomPx` also feeds bottom/read detection and is cleared on prepend/clear), and a programmatic preserve clamps `contentY` to non-negative, and the deferred/coalesced `bottom_reached` lets the last-message frame paint before the read-state/digest/tray/MDS work (`_reset_unread` also skips when nothing changed), so `contentHeight` can never report the middle of a long chat as the bottom; visible refs/last-seen still drive partial reads and anchor restore; while an anchor restore is pending, bottom pinning is blocked and `_stickBottom` is cleared; `ChatWidget._bottom_user_requested` keeps an unread chat from bottom-following a live message or re-rendering to the bottom until the user reaches it, then only a real wheel/scrollbar drag at the actual last delegate (`lastItemBottomPx`) or an explicit bottom jump emits the bottom report; content growth does not clear `_stickBottom` (only an upward user scroll does), and `_followPending` retries a pin after an active `_settleBottom`, so a live message in a focused tab keeps following the bottom. A 250 ms `visiblePoll` timer sends visible refs while the QML view is shown and not minimized: `QmlChatView._watch_window`/`_sync_poll_active` mirror the top-level window's show/hide/minimized state into the QML `viewActive` property (`eventFilter` handles `WindowStateChange`/`Show`/`Hide`/activation), `sendVisibleRefsNow` checks `root.visible && root.viewActive`, and Python report handlers check `reports_seen_allowed()`, so a missed `onContentYChanged` cannot stop last-seen updates while a minimized window stops polling and cannot advance `seen_ts`. A boundary re-render without an anchor restore restores the scroll fraction and resumes reports after 80 ms; `prepare_anchor_restore()` arms the anchor watchdog, and a missing anchor target emits `anchor_scroll_failed`. Older-history prepends preserve the first visible ref through `preserveAtIndex`, not a stale index; a `preserveSettled` signal serialises pages until the previous prepend has positioned, `preserveAtIndex` only clamps a genuinely negative/oversized `contentY` (never overwrites it with the pre-layout value), wheel and scrollbar share `_scrollToY`, near-top paging is user-gesture-only, the attached scrollbar is replaced by a custom thumb following a debounced, `contentHeight`-based `_scrollExtent` (the last delegate is not the initial range; once materialized and ready it settles the actual end), `_scrollExtent` never shrinks below the real last delegate (an underestimated `contentHeight` only grows it), a materialized ready last delegate is authoritative over an inflated `contentHeight` and a stale footer pad even when `lastVisibleIndex` is -1 (the extent is trimmed, the pad cleared and the wheel cannot bounce between the phantom range and the settled position), `atRealBottom` requires the final model row or the real last-delegate bottom to be visible so a mention/quote jump to a middle row is not mistaken for the bottom, a terminal/empty page calls `rearmNearTop()`, and an empty/duplicate page closes local paging instead of wedging it. The QML clear color follows the chat background, the first frame is primed after show, and `sceneGraphError`/`QMLPAINT` diagnostics report a failed black frame. `lastVisibleIndex` uses the effective range (not a stale `contentHeight`) and returns -1 rather than the model tail when `indexAt` fails away from the bottom; at a ready real last delegate it falls back to the final row. The anchor decision can still fall back to `_visible_refs`/`firstVisibleIndex`; releasing the anchor alone does not clear unread. XEP-0393 `>` blockquotes are converted to a QML-safe table with one row per source line, each carrying a coloured left cell and a subtle theme-derived background because QML `Text` ignores the WebEngine CSS border-left; nested quotes use an inline `▍` marker rather than a nested table. Ctrl+C copies the active selection through `ChatQmlBridge.copyText`/`QmlChatView.copy_selection`; QML rich-text line separators (U+2028/U+2029, plus CR/CRLF) are normalized to `\n` by `normalizeSelectionText` and defensively by `QmlChatView._copy_text`/`_set_primary_selection` (the QTextBrowser context selection also maps U+2028), so copied text keeps ordinary newlines; finishing a mouse drag also publishes the text as the Linux PRIMARY selection so middle-click paste works without overwriting the normal clipboard; composer clicks clear the QML selection. Double click on ordinary text selects the Unicode word and triple click selects the full logical line (handling plain and RichText line separators) using the system double-click interval; action targets (body links, mention senders, quote jumps) bypass multi-click and keep immediate single-click behaviour. The press only records the content-space click and counter (no editor activation); a 3 px drag starts selection lazily, double/triple release queues the word/line, coordinates map from `list.contentItem` into the target editor, drag hit-testing clamps to the visible viewport while auto-scrolling, lazy `TextEdit`s set explicit selection colours, and a pending word selection survives lazy loading and upgrades in place to the line on a rapid third click. QML message-context requests are deferred through `QTimer.singleShot(0, ...)` before `QMenu.exec` so the nested menu loop never runs inside a QML mouse signal handler; mouse handlers declare a formal `function(mouse)`. Action buttons use WebEngine's 17×14/16 px geometry with hover and the `...` menu button, in a fixed-width slot; the message `timeBox` reserves a fixed `timeReserveWidth` measured from a hidden full date+time glyph probe (widest digits) and right-aligns the timestamp inside it, so today's short `HH:MM:SS` and older dated timestamps produce the same action-slot indent and the timestamp does not shift (WebEngine uses `min-width: 21ch` for the same reason); the action bar is a hover-only lazy Loader, so hidden materialized rows do not allocate its controls; status/unread text, quote blocks, media previews and quick/reaction rows are Loader-backed and created only when present; the first unread message row renders both the divider and the message, the sender avatar spans two text lines (nick + body) with `PreserveAspectFit` and insets the text column, the action background is a separate centered plate inside a transparent slot-filling root (never the Loader-sized root itself), with width `actionsRow.implicitWidth + 4` (2 px padding each side) so only the actually visible action buttons are covered while the fixed slot still aligns the timestamp, a failed image preview shows an icon/file-name placeholder card, a hovered body link switches from the I-beam to `Qt.PointingHandCursor` through `Text.linkAt`, media previews honour `chat.media_preview` (the fallback URL is hidden when the image/audio/video card is shown; an empty body collapses to height 0 while a caption stays above it, and the preview sits before reactions/quick responses, matching WebEngine's body -> preview -> reactions order; audio uses the persistent root-level `InlineAudioEngine` with the same seek/volume/open controls (video keeps the lazy `InlineMediaPlayer`, but first resolves/caches the original through `ChatQmlBridge.prepareMedia` → `QmlChatView._prepare_inline_media` and plays the local `file://` in Qt Multimedia, with a `BusyIndicator`, `playbackFile`/`playbackPending`/`playbackError` model fields and in-flight deduplication; QML previews follow `chat.media_preview` without depending on WebEngine)), reaction chips show the same reactor/time tooltip as the WebEngine renderer (`compute_reactions` `title`); selection drags prevent ListView stealing, one shared QML scene per `ChatWindow` is moved to the active tab inside a stable wrapper `QWidget` (inactive tabs have no `QQuickWidget` or QML scene; a switch reparents only the wrapper through the next tab's layout slot, never the `QQuickWidget` itself, and invalidates the old tab's pending settle/bottom/anchor callbacks, and the scene is released when the last QML tab closes; prepared source rows are cached per `ChatWidget` across arbitrary tab switches without copying—detaching exports the materialized rows/lazy flags/window bounds and a content/settings/receipt/unread/participant/avatar signature, and returning restores them without rebuilding when unchanged, clearing the cache on close; every complete source swap (tab switch / `_replace_source` and snapshot restore) and non-overlapping window jump resets `MessageListModel`, because incremental `dataChanged`/insert/remove patching across chats leaves ListView delegate geometry stale (collapsed rows, negative last position, bogus bottom) while `replace_rows(..., force_reset=False)` is an explicit same-chat in-place opt-in, and `_settleBottom` refuses implausible last-delegate geometry instead of reporting bottom; bind-time QML setters/options skip unchanged values; detaching snapshots the live first-visible ref + viewport offset via `QmlChatView.scroll_anchor()`, and returning a user-scrolled-up tab clears stale bottom flags and restores that anchor after model replacement through `scroll_to_anchor`/`preserveAtIndex(index, offset)` instead of opening at the newest message, with the saved fraction as fallback while a read tab never scrolled up still opens at the bottom), model replacement resets the old scroll extent/footer pad, `lastItemBottomPx` and contentY, waits for two equal `contentHeight` measurements, then accepts the exact extent and clamps `contentY`; a deferred bottom/fraction scroll is applied only after that settle, a `scrollToIndex`/anchor jump requested during the replace is queued and applied after settle (visible refs stay suppressed while in flight), the ready last delegate is authoritative for both growing and shrinking `_rangeBottom()`, the wheel refreshes metrics before computing the limit, and explicit `atBottom` is refreshed so the jump button hides at the real bottom; visible reconciliation leaving zero unread at the real bottom clears the boundary via `mark_read` and repeated bottom/read calls are no-ops once clear, and an exact (materialized) range may shrink when the model does, so a short chat cannot inherit a longer chat's range or leave blank space below the last message, the list is non-interactive for drags and wheel-scrolls at `wheelScrollFactor` 0.75 (120-unit notch → 90 px, about three message rows); ordinary rows draw a thin separator, the scrollbar is shown only on overflow, floating buttons are 48 px, and a row HoverHandler reveals actions across the whole message. QML tabs use a 100-row sliding render window (`QML_WINDOW_ROWS`, `QmlChatView.set_window_rows`): the complete Python history remains available for unread/read-anchor/jump logic, but only the visible slice plus margins is materialized; near the top/bottom the window slides within the loaded source (near-bottom scrolling starts the slide before `bottom_reached`) and only at its edge asks ChatWidget for another page, while an explicit `QmlChatView.scroll_to_bottom` snaps the window straight to the source tail (`_ensure_tail_window`, `preserve=False`) so one floating-button click reaches the newest message from deep history instead of walking 50-row slides; a live tail may grow by `QML_WINDOW_SLACK` (capped at half the window) before trimming back to the window, avoiding a prefix drop/count relayout on every incoming message; a slide clears any active QML selection so stale row indexes cannot publish a huge selection; an older-page `prepend_messages` shifts the remembered old window bounds by the inserted row count before `_apply_window` uses them, so the overlap branch prepends/trims against the source slice the model actually holds (every older row appears once in source order, with no skipped rows or duplicated tail), and a forced tail refresh requested while the user is scrolled up stays armed on `_tail_refresh_on_focus` and replays when they reach the bottom or refocus the tab instead of replacing the loaded older window. Image previews use an aspect-sized box from SIMS dimensions or the cached thumbnail header (scaled to `appearance.media_preview_size`, with a compact 3:2 fallback while unknown): the fallback card and loaded thumbnail share it, so wide screenshots do not sit in a tall empty slot and a known-size preview arrival swaps the image source without changing delegate height; count/content-height/typing bottom pins are coalesced through an 80–100 ms single-shot timer while explicit wheel/jump actions settle immediately. HTTP uploads fill SIMS width/height from the local image header. This bounds delegate memory without an estimated-height virtual list, so reactions and other row-height changes still work because every row in the window stays materialized. `pauseMedia()` stops inline media when the viewer opens. The typing indicator is a `ListView.footer` item (not an overlay): `typingHeight` joins the tail range (`lastItemBottomPx + typingHeight` in `_rangeBottom`/`_acceptScrollExtent`/`_settleBottom`), so it scrolls below the last message; a bottom-pinned chat re-settles when it appears, while a scrolled-up view keeps its `contentY`. |
| `chat.history_limit` | `50` | History window: how many recent messages a tab loads on open (10–1000, Preferences → Chat → «Общие»/«General»; applies to 1:1 and MUC). `MainWindow._load_history_async` loads this many from local SQLite and sets `ChatWidget._window_size`; DB/MAM requests page in `_HISTORY_PAGE` (60) steps. Backward MAM paging passes the visible oldest row's archive id as RSM `before` (`JabberClient.fetch_history_mam(before_id=...)`), because some MUC archives ignore the form `end` and return their oldest page. `application.history_limit` is a legacy mirror. |
| `chat.spellcheck_enabled` | `true` | Optional enchant/pyenchant spell checking in the message input. Without the `enchant` module, `libenchant` or installed dictionaries it is a silent no-op. |
| `chat.spellcheck_languages` | `[]` | Enchant dictionary tags to use. Empty = automatic: UI language + system locale + English, limited to installed dictionaries. Several tags may be selected; a word is accepted by any active dictionary. Words whose script has no active dictionary are skipped. |
| `chat.mds_displayed_throttle` | `3` | Seconds (1–30) between XEP-0490 `displayed` publishes for **partial** read progress while scrolling (Preferences → Chat → «Общие»/«General»). `MainWindow._on_chat_last_seen` arms a single-shot `_mds_throttle_timer` carrying the newest seen stanza-id; reaching the bottom still publishes immediately. Applied live from `_on_settings_applied`. |
| `chat.unfocused_counts_as_read` | `true` | Count messages in a visible but unfocused chat window as read (Preferences → Chat → «Общие»/«General»). Off requires the chat window to be active (`isActiveWindow()`); a minimized or hidden window is never treated as read. `MainWindow._chat_area_on_screen()` checks `isVisible()` + `isMinimized()`/`QWindow` visibility, `_chat_area_available()` combines that with the focus policy; seen/bottom/viewport/reload paths and `ChatWidget._on_last_seen`/`_on_view_bottom` (`QmlChatView.reports_seen_allowed()`) are gated, and activating the chat reconciles visible unread (`_deferred_active_chat_anchor`). Applied live. |
| `chat.allow_incoming_deletions` | `true` | Apply a peer's XEP-0424 retraction (Preferences → Chat → «Общие»/«General»). On: the message becomes a tombstone; off: it keeps its body and gains a "✕" marker. Applied live to the client from `_on_settings_applied`. |
| `chat.allow_moderation` | `true` | Apply a moderator's XEP-0425 retraction (Preferences → Chat → «Конференции»/«Conferences»). On: the message becomes a "Retracted by a moderator" tombstone with the reason; off: it keeps its body and gains a "✕" marker. It only governs the receive side — the moderator action in the message menu is unaffected. |
| `chat.confirm_retraction` | `false` | Ask for confirmation before retracting one of our own messages (message menu "Delete" / inline "✕"). |
| `chat.whiteboard_show_status` | `true` | Show a chat status line when a whiteboard session starts/ends («Начата сессия рисования» / «Сессия рисования завершена»), Preferences → Chat → «Общие»/«General». `MainWindow._on_whiteboard_activity` (from the manager's `whiteboard_activity(peer, active)`). |
| `chat.whiteboard_image_upload` | `auto` | How a whiteboard image is embedded (Preferences → Chat → «Конференции»): `auto` = upload via HTTP File Upload (XEP-0363) when the peer advertises `urn:xmpp:http:upload:0` (falling back to an inline `data:` URI); `embed` = always inline `data:`, compatible with the minimal profile. `WhiteboardDialog._image_upload_mode`. |
| `emoji.recent` | `[]` | Most recently used XEP-0444 reaction emoji (up to 24, most recent first), shown in the picker's «Недавние» area above the category tabs. Updated by `MainWindow._remember_emoji`. Stored as literal UTF-8 emoji (the TOML writer uses `ensure_ascii=False`). |
| `chat.muc_name_source` | `from_name` | Conference display-name source (Preferences → Chat → «Конференции» + info label tooltip): `from_name` = bookmark name → room/disco name → JID localpart; `from_vcard` = bookmark name → vCard `fn` → vCard `nickname` → room/disco name → JID localpart. A bookmark name equal to the room JID is ignored. Applied live by `MainWindow._refresh_muc_names` (tab title + roster). |
| `chat.transport_invite_display` | `events` | Transport/gateway MUC invitations: `events` (Events row with Join/Ignore), `ignore`, or `full` (OSD + `IncomingInviteDialog`). Contact invitations are never filtered. |
| `appearance.roster_font` / `roster_font_size` | `""` / `0` | Roster typeface (QSS); `""`/`0` = Qt default. Rendered by `MainWindow._apply_roster_font`. |
| `appearance.chat_font` / `chat_font_size` | `""` / `0` | Chat font (pt) injected as a `body { font-family; font-size; } !important` override by `ChatThemeFactory.set_chat_font`; avatars/images are unaffected. |
| `appearance.nick_font` / `nick_font_size` | `""` / `0` | Message-nickname font (pt) via `ChatThemeFactory.set_nick_font`: a `.sender { … } !important` rule, plus a `<span class="sender">` wrapper around `%sender%` when the skin has no sender class (candy); `""`/`0` = inherit the chat font. |
| `appearance.participant_font` / `participant_font_size` | `""` / `0` | MUC participant sidebar font applied to `ChatWidget._users_list` by `ChatWidget.set_participant_font`; remembered per `ChatWindow` for new MUC tabs. Ctrl+wheel over the list changes only the size. |
| `appearance.input_font` / `input_font_size` | `""` / `0` | Message input font (`ChatWidget.set_input_font`, remembered per `ChatWindow`); defaults to the chat font. Ctrl+wheel over the input changes only the size. |
| `appearance.muc_subject_font` / `muc_subject_font_size` | `""` / `0` | MUC subject header font — the «Тема:» button and the topic text, not the room name (`ChatWidget.set_subject_font`, remembered per `ChatWindow` as `_subject_font`; Ctrl+wheel over the header changes only the size). |
| `appearance.menu_font` / `menu_font_size` | `""` / `0` | Menu bar + dropdown/context menu font, applied app-wide by `MainWindow._apply_widget_fonts` via a `QApplication` stylesheet (`QMenuBar, QMenu { … }`). |
| `appearance.tab_font` / `tab_font_size` | `""` / `0` | Tab-title font (chat, roster and preferences tab bars) via `QTabBar { … }`. |
| `appearance.selector_font` / `selector_font_size` | `""` / `0` | Combo-box (selector) font via `QComboBox { … }`. |
| `appearance.avatar_radius` | `20` | Avatar corner rounding in %, 0 = square … 100 = circle (`include.avatars.rounded_avatar`); applied live to the roster (`RosterStyle.set_avatar_radius`), the MUC participant list (`ChatWindow.set_avatar_radius`) and the Muji window (`MujiCallWindow.set_avatar_radius`). Preferences → Appearance → «Разное». |
| `appearance.tooltip_avatar_size` | `64` | Avatar size (px, 32–256) in the shared rich-text tooltip (`ui/tooltip.set_avatar_size`); used by the roster and MUC participant tooltips. |
| `appearance.tooltip_font` / `tooltip_font_size` | `""` / `0` | Tooltip text font (Preferences → Appearance → «Шрифты»): the shared rich tooltip (`ui/tooltip.set_font`) and, via a `QToolTip { … }` rule in `MainWindow._apply_widget_fonts`, the native Qt tooltips. Long content can request wrapping (`tooltip.show(..., wrap=True, max_width=…)`, used by the MUC subject); `_place` picks a below/above/left/right side that fits on screen and clamps without covering the pointer, so a popup near a screen edge cannot trigger the roster's `leaveEvent` and hide itself. |
| `appearance.service_browser_font` / `service_browser_font_size` | `""` / `0` | Service-browser tree font (Preferences → Appearance → «Шрифты»); icons scale proportionally (16→32/48 px). Ctrl+wheel over the tree persists the size immediately; action buttons keep their geometry. |
| `appearance.prefs_nav_font` / `prefs_nav_font_size` | `""` / `0` | Preferences section-navigator font; icons scale proportionally (24→48/64 px) and the list width grows. Ctrl+wheel and the «Шрифты» rows apply it; the zoom is saved immediately. |
| `appearance.roster_bg_color` | `""` | Roster background: empty = system `QPalette.Base`, explicit hex = fixed user colour (`MainWindow._apply_roster_colors` → `RosterStyle.set_colors` + viewport palette; `RosterWidget.paintEvent` fills with `style.fill_color()`). |
| `appearance.roster_group_bg_color` | `""` | Roster group header stripe: empty = system `QPalette.Window`, explicit hex = fixed user colour (`RosterStyle.group_fill_color`/`paint_group`). |
| `appearance.chat_bg_color` | `""` | Chat background: empty = system `QPalette.Base`, explicit hex = fixed colour. `MainWindow._chat_theme_colors()` derives contrasting text/muted colours; `ChatThemeFactory.set_chat_bg_color` injects `body { background-color: … !important; background-image: none !important; color: … }` for both 1:1 and MUC factories. The message separator keeps `#ccc` on light backgrounds and uses a subtle 20 % text/background blend on dark ones. |
| `appearance.muc_highlight_color` | `#e53935` | MUC mention highlight color used by `ChatThemeFactory.set_highlight_color` in the XEP-0393 highlight `<span>`. |
| `appearance.colored_muc_nicks` | `true` | Colorful MUC nicknames: per-participant colors for message senders and the participant sidebar (`NickColorAllocator`, see §9.5). |
| `appearance.roster_show_avatars` | `true` | Show/hide vCard avatars in roster rows. Applied live via `MainWindow._apply_roster_options` → `RosterStyle.set_options`; gated in `RosterStyle.paint_user`. |
| `appearance.roster_show_activity` | `true` | Show/hide the PEP activity icon (XEP-0108) in roster rows, drawn from the same icon set as the mood/activity picker (`pep.activity_icon_path`). |
| `appearance.roster_show_mood` | `true` | Show/hide the PEP mood icon (XEP-0107) in roster rows (`pep.mood_icon_path`). |
| `appearance.roster_show_clients` | `true` | Show/hide the client icon (XEP-0115 caps node → `include/clients.py` → `resources/clients/<size>/`) in roster rows, drawn right after the avatar (`UserItem.client_icon`). |
| `appearance.roster_sort_by_status` | `true` | View menu «Сортировать по статусу»: rank contacts by presence (chat → online → away → xa → dnd → offline, name as tie-break) instead of alphabetically inside a group (`RosterWidget.set_sort_by_status`). |
| `appearance.roster_sort_by_unread` | `true` | View menu «Сортировать по непрочитанным»: contacts with unread messages lead the list, then the presence/name order inside each part (`RosterWidget.set_sort_by_unread`). |
| `appearance.roster_show_groups` | `true` | View menu «Показывать группы»: off draws the real contacts as one flat list (one row per JID, sorted by the active options); conferences and private messages keep their virtual group headers (`RosterWidget.set_show_groups`). |
| `appearance.roster_show_offline_groups` | `false` | View menu «Показывать оффлайн-группы»: off hides a real contact group when every member is offline and has no unread messages; virtual groups are never hidden (`RosterWidget.set_show_offline_groups`). |
| `appearance.roster_show_offline` | `true` | View menu «Показывать оффлайн-контакты»: show/hide offline contacts (`RosterWidget.set_show_offline`). A non-empty roster search bypasses this filter, so an offline contact is still found. |
| `appearance.roster_show_self` | `false` | View menu «Показывать свой контакт»: show the account's own JID (a self-contact the server may return) as a virtual «Свой контакт» row at the top of the roster (`MainWindow._sync_self_roster`); off hides it (`_add_roster_item` always skips the own JID). |
| `appearance.roster_collapsed_groups` | `[]` | Names of roster groups collapsed by the user; `RosterWidget.group_toggled` plus `MainWindow._on_roster_group_toggled` save it and `add_group` restores the state after a rebuild. |
| `appearance.muc_show_avatars` | `true` | Show/hide participant avatars in the MUC participant sidebar (Preferences → Appearance → «Конференции»; live via `ChatWindow.set_muc_participant_options`). |
| `appearance.muc_show_clients` | `true` | Show/hide participant client icons (XEP-0115 caps of the occupant) before the avatar in the MUC participant sidebar and its tooltip. |
| `appearance.muc_show_hats` | `true` | Show/hide XEP-0317 hat chips under messages in a MUC chat (Preferences → Appearance → «Конференции»; live via `ChatWindow.set_muc_hats_visible`). Off keeps the hats in the participant tooltip. |
| `appearance.muc_participant_width` | `0` | Remembered MUC participant sidebar width in px (`0` = default 180); saved on splitter drag, restored for new MUC tabs. |
| `appearance.interface_mode` | `separate` | Chat layout: `separate` (own top-level window) or `unified` (embedded beside the roster in a `QSplitter`). Applied live by `MainWindow._apply_interface_mode`; selector in Preferences → Appearance → «Разное». See §8.1. |
| `appearance.show_unread_in_tabs` | `true` | Psi-style unread indicator on the chat tabs and the window title (`ChatWindow.set_unread`/`set_show_unread_in_tabs`): `[N] name` with `#cc0000` for a 1:1/private chat with unread (a conference only when a message mentions us), the window title summing the open tabs. Off hides the prefix, the color and the title total. Preferences → Appearance → «Разное». A minimized chat surface (`_chat_area_available`, not `isVisible()` alone) is not treated as read, so the title counter still updates. |
| `appearance.emoticon_unicode_replace` | `true` | With the `unicode` emoticon theme, replace text smileys (`:)`, `:-D`, `(K)` …) with unicode emoji from `include.emoticons.unicode_map()` (`smile_to_html(..., unicode_replace=True)`); drawn with the platform font (no chat-font override). Preferences → Appearance → «Темы». |
| `ui.language` | `""` | UI language code (`en`/`ru`/`uk`); empty = auto-detect from the system locale. Selector in Preferences → Stanza IM → «Общие» (options from `i18n.available_languages()`); `MainWindow.__init__` calls `load_i18n(saved or None)` after `Config`, so it applies on the next start. |
| `appearance.osd_font` / `osd_font_size` | `""` / `0` | OSD notification font; `OsdManager.apply_font` re-renders visible popups. |
| `appearance.osd_bg_color` | `#282828` | OSD bubble background color (rendered with `osd_opacity` as the alpha) via `OsdManager.apply_colors` → `_OsdWindow.apply_style`. |
| `appearance.osd_font_color` | `#ffffff` | OSD text color applied to all OSD labels (`_OsdWindow._stylesheet`). |
| `appearance.osd_opacity` | `92` | OSD background opacity in percent (0–100); the alpha is `round(opacity/100*255)`. |
| `notifications.osd_width` | `280` | OSD notification width in px (160–600, Preferences → Notifications → OSD); applied live by `OsdManager.apply_width`. |
| `status.auto_away` / `away_minutes` | `false` / `5` | Auto-switch to Away after inactivity (see below). |
| `status.auto_xa` / `xa_minutes` | `false` / `15` | Auto-switch to Extended Away; must be ≥ `away_minutes`. |
| `status.auto_status_message` | `""` | Single shared status text sent with the auto Away/XA presence (`MainWindow._check_auto_status`); when empty the previous status text is kept. Returning activity resumes `status.last_status` with an empty message, so the auto text is cleared. |
| `status.message` | `""` | User's presence status message; sent with every presence (`MainWindow._send_presence`) and edited from the roster bottom bar. |
| `status.mood` | `""` | Last published XEP-0107 mood key (cleared with `""`); republished on `session_started`. |
| `status.activity` | `""` | Last published XEP-0108 activity, stored as `group` or `group/sub`; republished on `session_started`. |

### 4.3 File Reception Settings (`files.*`, Preferences → Stanza IM → File Receiving)

| Key | Default | Meaning |
|-----|---------|---------|
| `files.auto_accept` | `false` | Automatically accept incoming P2P file offers and save them into `files.download_dir` (unique name) without a dialog. |
| `files.download_notifications` | `true` | Show an OSD notification when an incoming file offer is accepted. |
| `files.download_dir` | `""` | Directory for received files; empty falls back to `$XDG_DOWNLOAD_DIR` / `~/Downloads` (`include/utils.default_download_dir`). |
| `files.verify_hashes` | `true` | Verify a downloaded file against the XEP-0300 hashes it was announced with (XEP-0385 SIMS or Jingle FT); a mismatch adds a service line to the chat. Only runs when a hash was announced (Preferences → file transfer). |
| `files.encryption` | `prefer` | JET-OMEMO policy for P2P transfers: `off`, `prefer` (encrypt when both sides support it), `require` (only encrypted outgoing transfers; plain incoming offers are still accepted) or `strict` (additionally reject plain incoming offers). Files uploaded over HTTP from an OMEMO chat are always encrypted (XEP-0454). |

### 4.4 Call Settings (`devices.*`, `calls.*`, Preferences → Devices)

| Key | Default | Meaning |
|-----|---------|---------|
| `devices.audio_input` | `""` | Microphone device id (Qt Multimedia); empty = system default. |
| `devices.audio_output` | `""` | Speaker device id; empty = system default. |
| `devices.video_input` | `""` | Camera device id; empty = system default. |
| `devices.camera_mode` | `""` | Camera source mode `WxH@F[:pixelformat]` (from Qt Multimedia's list); empty = the driver default. |
| `devices.screen_share_fps` | `5` | Screen-sharing frame rate (2/5/10/15). |
| `devices.screen_share_max_width` | `1920` | Screen-sharing output box width (`0` = no limit on that side); only downscales. |
| `devices.screen_share_max_height` | `1080` | Screen-sharing output box height (a legacy width-only value gets a 16:9 height). |
| `calls.auto_accept` | `false` | Automatically accept incoming 1:1 calls (no prompt). |
| `calls.audio_codec` | `auto` | Preferred audio codec (`auto`/`opus`/`g722`/`pcmu`/`pcma`), set via `RTCRtpTransceiver.setCodecPreferences` before an offer/answer. |
| `calls.video_codec` | `auto` | Preferred video codec (`auto`/`vp8`/`h264`); a codec cannot change during a call. |
| `calls.audio_bitrate_kbps` | `96` | Opus target bitrate (16–128); applied when the encoder is created. |
| `calls.video_bitrate_kbps` | `1000` | VP8/H264 target bitrate (100–1500) and a hard ceiling: REMB may lower it, never raise it above the setting. A live quality choice is written back here. |
| `calls.video_max_height` | `0` | Outgoing camera height cap (0 = source size, 1080/720/480/360 presets); downscale only. |
| `calls.motion_boost` | `false` | Opt-in fast local-motion bitrate recovery (10% every 500 ms while loss is below 5%); applied to active calls live. |
| `calls.incoming_max_kbps` | `0` | Ask the peer to keep incoming video below this cap (0 = auto; 200/500/1000/1500 presets) by clamping our REMB feedback. |
| `calls.pip` | `true` | Default for new 1:1 video calls: show a picture-in-picture view of our outgoing camera/screen. The in-call button changes only that call and is not persisted. |
| `chat.image_limit_chat_mb` | `5` | Maximum announced/cached image size for previews in 1:1 and private chats; larger images show a fixed placeholder with «Загрузить изображение» (0 = unlimited). |
| `chat.image_limit_conference_mb` | `2` | Same limit for conference images. |

Spell checking requires the `enchant` module (Debian `python3-enchant`, or
the optional `spellcheck` extra with `pyenchant`) plus system
`libenchant-2-2` and `hunspell-*` dictionaries; without them the input feature
is a silent no-op.

Calling requires the optional `calls` extra (`aiortc`); without it the call
menus stay disabled (`NullMediaEngine`). STUN/TURN are resolved by
`client.ice_servers()` from XEP-0215, then the connection settings' STUN/TURN
endpoint, then DNS SRV.

### 4.5 Performance Settings (`performance.*`, Preferences → Stanza IM → Performance)

The chat renderer selector (`chat.renderer`) lives on this tab next to the
WebEngine controls. When `qml` is selected, `webengine_mode`,
`webengine_memory_mode` and `webengine_cache_mb` are disabled and a note
explains that they are kept but unused; switching back to WebEngine restores
their controls.

| Key | Default | Meaning |
|-----|---------|---------|
| `performance.defer_ui_build` | `true` | Show the login window before the heavy widgets are built. `MainWindow(app, defer=True)` builds only the shell + login/splash pages; `app.run()` shows it and then calls `build_deferred()` (idempotent) on the next event-loop turn. `false` = the old synchronous build (used by tests). |
| `performance.omemo_load_mode` | `lazy` | `lazy`: `xmpp/omemo/availability.py` uses `find_spec` (no heavy import) and the real import runs at OMEMO plugin registration (login); `startup`: the background probe imports the backends right after the window is shown; `off`: `availability.set_disabled(True)` (sticky) — never imported, OMEMO unavailable even when installed. |
| `performance.calls_load_mode` | `lazy` | `lazy`: the aiortc engine is created on the first call; `startup`: `JingleRtpManager.warmup()` loads it when the client is created; `off`: `available` is false and aiortc is never imported (call menus hidden, and the Preferences «Устройства» page shows a notice instead of importing `xmpp.media`). Passed to `JabberClient` from the config. |
| `performance.webengine_mode` | `full` | `full` = WebEngine + previews (per `chat.media_preview`); `no_preview` = WebEngine but previews forced off; `off` = WebEngine disabled for the WebEngine renderer (`ui/chat_view.py` skips the import, all chats use the `QTextBrowser` fallback, no Chromium stack). `chat.renderer=qml` disables WebEngine in every mode for chat, the video viewer and previews (`constants.resolve_webengine_enabled`), so the WebEngine settings are ignored (disabled with a note in Preferences); QML previews always follow `chat.media_preview`. Applied before the window; renderer changes take effect on restart. |
| `performance.webengine_memory_mode` | `moderate` | `QTWEBENGINE_CHROMIUM_FLAGS` set before `QApplication`: `off` / `moderate` (`--renderer-process-limit=1`, `--js-flags=--max-old-space-size=128` and background-service disables) / `aggressive` (+ `--disable-gpu`). A user-set env value is respected. |
| `performance.webengine_cache_mb` | `50` | HTTP cache cap of the default `QWebEngineProfile` (`ui/url_schemes.configure_default_profile`; cookies in memory only, plugins/popups disabled); `0` = no cap. |
| `performance.qtmm_hw_decode` | `false` | Qt Multimedia FFmpeg hardware video decoding. `false` sets `QT_FFMPEG_DECODING_HW_DEVICE_TYPES=,` before `QApplication` (software HEVC/H.265; avoids the `AVHWFramesContext` seek segfault). `true` leaves hardware enabled; a user-set env value wins. Takes effect after a restart. |

Deferred loads and the Chromium flags/cache apply on the next restart.

The Devices page also provides hardware **self-tests** (disabled while a call
owns the devices): a live microphone peak meter, a speaker test tone and a
camera preview window (`ui/device_test.py`). The self-test controls are
icon-only buttons on the same row as the device selector (the mic control
toggles the meter, whose level bar sits on the same row). The mic meter and the
call's capture track read the `QAudioSource` stream directly (`io.read()`/
`readyRead`) and never gate on the QIODevice's `bytesAvailable()` — it can report 0 while
audio is streaming, which froze the meter and made calls one-way — so a live
PulseAudio capture always reaches the app. Capture/playback negotiate a
device-supported format (`isFormatSupported`, falling back to
`preferredFormat`) and convert to the encoder's s16/stereo/48 kHz 20 ms frames;
already-matching frames bypass aiortc's audio resampler (a PyAV/FFmpeg
compatibility shim in `xmpp/media.py`).

### 4.5 Map Settings (`map.*`)

| Key | Default | Meaning |
|-----|---------|---------|
| `map.tiles_url` | `https://tile.openstreetmap.org` | OSM tile server (``.../{z}/{x}/{y}.png``); empty disables fetch |
| `map.tile_cache_mb` | `64` | Tile cache size cap (LRU, `TileCache.prune`) |
| `map.tile_cache_days` | `14.0` | Tile TTL before pruning |
| `map.follow` | `true` | Auto-recenter the map on a new fix (toolbar toggle) |
| `map.window` | 700×520 | Map window geometry (`{width, height, x, y, maximized}`) |

The tile cache lives under `$XDG_CACHE_HOME/stanza-im/tiles/` (mirrors the
media cache layout: `{z}/{x}/{y}.png` + `index.json`).

### 4.6 Notification Settings (`notifications.*`)

| Key | Default | Meaning |
|-----|---------|---------|
| `notifications.tray_conference` | `mention` | Conference messages that make the tray blink / participate in middle-click cycling: `never`/`mention`/`all`. 1:1 and PM chats always count by unread. See §12. |
| `notifications.popups` | `system` | Tray balloons: `off`/`system`/`system_messages` (a legacy bool is coerced by `tray.normalize_popups_mode`). See §12. |
| `notifications.sound_theme` | `default` | Sound theme id from `resources/sounds/` |
| `notifications.sound_first_message` | `false` | Play `new_message` when a 1:1/PM arrives and no tab is open |
| `notifications.sound_any_message` | `false` | Play `message` when a 1:1/PM arrives with the tab open but unfocused |
| `notifications.sound_low_priority_message` | `false` | Also play the 1:1/PM event for a low-priority contact; enabled only while `sound_first_message` or `sound_any_message` is on |
| `notifications.sound_muc_mention` | `false` | Play `message` on a MUC mention of our nick |
| `notifications.sound_low_priority_muc` | `false` | Also play a conference-mention sound for a low-priority room; enabled only while `sound_muc_mention` is on |
| `notifications.sound_on_send` | `false` | Play `message_send` when we send a message (1:1/PM/MUC) |
| `notifications.sound_ft_start` | `false` | Play `ft_start` on an incoming Jingle file transfer |
| `notifications.sound_ft_finish` | `false` | Play `ft_finish` when a transfer finishes |
| `notifications.sound_contact_online` | `false` | Play `contact_online` on an offline→online transition |
| `notifications.sound_contact_offline` | `false` | Play `contact_offline` on an online→offline transition |
| `notifications.sound_call_incoming` | `true` | Loop `resources/sounds/effects/ringtone.wav` while an incoming 1:1 call prompt is open (`_start_call_ring`/`_stop_call_ring`). |
| `plugins` | `{}` | Plugin registry: plugin id → enabled flag (see §5.4). Written by `PluginManagerDialog` («Ок»); read by `MainWindow._apply_plugins` at startup and live. |
| `plugin_settings` | `{}` | Per-plugin settings: plugin id → `{key: value}` (`plugins.settings_section`). Kept apart from the boolean enable flag; a settings-capable plugin writes its own values when its «Настроить» dialog is accepted. |
| `omemo.enabled` | `true` | Enable OMEMO (XEP-0384) when the stack is installed. |
| `omemo.blind_trust` | `true` | BTBV: blindly trust (and encrypt to) new devices until verified; off = strict (only manually trusted devices). |
| `omemo.alias_sync` | `true` | Mirror device names to the private PEP node `urn:xmpp:omemo:aliases:0`; skipped when the account domain does not advertise private PEP/publish-options. |
| `omemo.auto_enable` | `true` | Switch a chat to OMEMO when an encrypted message arrives. |
| `omemo.show_warnings` | `true` | Show chat warnings for new/untrusted devices. |
| `omemo.default_mode` | `off` | Default per-chat encryption mode (`off`/`omemo`). |

## 5. Main Window (`ui/main_window.py`)

Layout: `QMainWindow` with a `QStackedWidget` containing three pages:

| Page | Index | Content |
|------|-------|---------|
| Login | 0 | `LoginWidget` — JID, password, status, connect |
| Splash | 1 | Progress bar + status label + Cancel button |
| Roster | 2 | Status combo + search bar + `RosterWidget` in `QScrollArea` |

Window properties:
- Title: "Stanza IM" (with unread count prefix when applicable)
- Minimum size: 280×500, default: 300×600
- Close button hides to tray instead of quitting
- Tray icon always visible

### 5.1 State Transitions

```
Login → (connect) → Splash → (success) → Roster
Splash → (failure) → Login (with error message)
Roster → (close) → Tray (hidden)
Tray → (show) → Roster
Roster → («Действия» → «Завершить сеанс») → Login (client dropped)
```

The Splash is a **determinate progress report** (`MainWindow._set_splash(text,
percent)`): «Подключение…» (10 %) → «Аутентификация…» (20 %) → «Соединение
установлено» (60 %) → «Получение списка контактов…» (80 %, on `session_started`)
→ «Готово» (100 %, on `roster_received`, then the roster page is shown after a
short delay). The roster page is switched on the actual `roster_received`, not a
fixed timer. `_on_login` renders the **cached** roster before the client is created
(`MainWindow._show_cached_roster`: `roster_cache.load`, cached avatars
pre-filled) with a thin progress bar above the status combo, so pressing
Connect shows the roster immediately and the connection runs in the background;
`client.seed_roster_cache()` then loads it for XEP-0237 versioning, and the
splash is kept only for a first login without a cache. `_connect_async` waits for the session to
actually start (a `_session_ready` future, `_SESSION_TIMEOUT_S` = 30 s), since
`connect_async()` resolves even when every attempt failed; a failure goes to the
offline state on the roster (`_on_connect_failed`) and the tray stays offline
until a real session. The initial connect is **terminal and monotonic**
(`_connect_progress_active`/`_conn_progress_value`): the roster often arrives
before `_on_session_started`, so the post-session 60 % write in `_connect_async`
runs after the finish — `_set_conn_progress` is a no-op once the connect finished
and never steps the value backwards, so the bar cannot resurrect at 60 %.

The Actions menu carries «Завершить сеанс» (above «Выход», same
`gtk-quit.png` icon) → `MainWindow._logout`: flush unread/roster cache,
disconnect the client and drop it, clear the per-account UI state
(`_reset_account_ui`) and return to the login page with the saved JID
prefilled. The unread counters stay on disk (bound to the account) and the
application keeps running, unlike «Выход» (`_quit`).

### 5.2 Auto-Status

When `status.auto_away` / `auto_xa` are enabled, `MainWindow._check_auto_status`
(a 30 s idle timer; activity tracked by an application-level `eventFilter`)
sends Away / Extended Away presence once `idle_minutes` reaches
`away_minutes` / `xa_minutes` (XA wins when both are due; the Preferences page
forces `xa_minutes` ≥ `away_minutes`). The optional shared
`status.auto_status_message` rides along with that presence; when empty, the
previously stored status text is kept. Returning activity resumes
`status.last_status` with an empty message, so the auto text is cleared and
never sticks. Manual status changes reset the auto-applied state.

The auto-status field in Preferences → Status is a vertically fixed
`QPlainTextEdit` (max 70 px): it must not be vertically expanding, or the
page's `QFormLayout` (`ExpandingFieldsGrow`) spreads every row evenly over the
dialog height and the section looks gapped.

### 5.3 XML Console (`ui/xml_console.py`)

Actions → «XML-консоль» (directly under the disabled «Профили» item) opens a
non-modal `XmlConsoleDialog` (singleton kept on `MainWindow._xml_console`,
raised on reopen). It captures the raw stream from the `slixmpp.xmlstream`
logger — the same `SEND:`/`RECV:` dump as `-x` and the file log, so both
directions are seen. A `_XmlConsoleLogHandler` parses the `SEND: `/`RECV: `
prefix (decoding bytes arguments), ignores other debug records and forwards
each payload through the dialog's `stanza_captured` signal.

| Element | Behaviour |
|---------|-----------|
| Output | Read-only `QPlainTextEdit`, monospace, dark background; selectable/copyable |
| Legend | One full-width row under the output: per kind a coloured square with ↓ (incoming) / ↑ (outgoing); tooltip `xml_console_legend_hint` |
| Filter | Checkboxes Сообщения / Присутствия / IQ / SM / Прочее (all on) + substring JID field; re-renders the buffer live |
| Enable | Off by default; remembers the logger level, sets `slixmpp.xmlstream` to DEBUG and adds the handler; disabling/closing removes it and restores the level (no-op under `-x`/`-l`) |
| Export | Writes the currently displayed text to a file |
| Clear | Empties the buffer and the view |
| Input XML | `XmlInputDialog` (multiline + Отправить/Отмена) → `client.send_raw_xml(text)` |

The JID field is a case-insensitive **substring** match over the full `from`/`to`
(resource included); an empty field matches everything. So
`conference.linuxoid.in` catches every room on that service regardless of the
room or nickname.

Classification: `message|presence|iq` by local name, accepting both a bare tag
and `xmlns="jabber:client"` (slixmpp omits the default namespace from top-level
stanzas), `urn:xmpp:sm:*` → SM, everything else (CSI, stream header/footer) →
«Прочее». Each stanza is pretty-printed with `minidom` (two-space indents,
text-only elements stay on one line, unparseable payloads unchanged). Colours —
incoming: message red, presence orange, iq turquoise, sm blue; outgoing:
message yellow, presence green, iq light blue, sm purple; other grey — are
repeated by the legend row under the output (coloured square + ↓ incoming /
↑ outgoing, per kind).
`send_raw_xml` accepts several top-level elements, strips an XML declaration
and gives an `<iq>` without an `id` one before sending. The buffer is capped at
5000 entries. Incoming non-stanza stream elements (SASL
challenge/success/proceed, `<stream:features>`) are not part of the raw dump and
therefore do not appear.

### 5.4 PEP Manager (`ui/pep_manager_dialog.py`)

Actions → «PEP-менеджер» (right after «XML-консоль», same icon) opens a
non-modal `PepManagerDialog` with a `QStackedWidget`:

- **List**: `client.pep_list_nodes()` queries `disco#items` on the account's
  bare JID; items without a `node` (the account's resources) are skipped. The
  list shows node + name; the four buttons — Refresh (`reload.png`), Delete
  (`process-stop.png`), Settings (`edit.png`), Open (`service-discovery.png`) —
  are icon+text, and Delete/Settings/Open are enabled only for a selection.
- **Open**: the node's items XML from `client.pep_get_node_items(node)`, pretty
  printed with `xml_console.format_xml`; buttons «Назад» and «Копировать».
- **Settings**: the `pubsub#owner configure` form
  (`client.pep_get_node_config(node)`) rendered by `DataFormWidget`; buttons
  «Назад» and «Применить» (`client.pep_set_node_config`).

**Delete** confirms first (`client.pep_delete_node`). All requests run through
`MainWindow._start_task`.

### 5.4.1 Plugin Manager (`ui/plugin_manager_dialog.py`)

Actions → «Плагины» (`exec.png`) opens the singleton `PluginManagerDialog`
(after warning about saved-enabled plugins that are missing on disk, via
`plugins_missing_warning`; the client keeps running). It wraps the reusable
`PluginManagerWidget`: a `QTreeWidget` grouped by category (a tri-state checkbox
per category, one checkbox per plugin) that opens fully expanded, a «Настроить»
button and «Ок»/«Отмена».
«Ок» writes the flags to the `plugins` config section and emits
`plugins_changed`; `MainWindow._apply_plugins` then activates/deactivates the
affected plugins live — a plugin adds/removes its roster tab through
`MainWindow._add_roster_tab`/`_remove_roster_tab` (see
`stanza_im/plugins/notes/`, §14.8.2). «Настроить» is enabled only for a selected
plugin that announces `PLUGIN_HAS_SETTINGS` and `open_settings`; the plugin
opens its own dialog and persists its values in `[plugin_settings.<id>]`. The
Preferences → «Плагины» page embeds the **same widget**; its `apply_checked()`
runs on Preferences «Ок»/«Применить» and `plugins_applied` drives the live
apply (both managers rebuild so they stay in sync). The bundled
Notes plugin's tab is appended after the built-ins (`roster`/`bookmarks`/
`events`); `_tab_index`/`_tab_key` resolve the live `_roster_tab_keys` list.

### 5.5 Help Menu — Connection / Certificate / Server Info / Cache

The «Справка» menu holds three session-gated non-modal entries
(`_set_info_actions_enabled`, toggled on `session_started`/`stream_resumed` and
off on disconnect/auth/TLS failure) plus «О кэше», which needs no session:

- «О подключении» — `ui/connection_info_dialog.ConnectionInfoDialog` renders
  `connection_info_lines(info)` from `client.connection_info()` (the same lines
  as the Preferences connection tooltip): mode, TLS version, cipher, SASL
  mechanism, keep-alive, SM/CSI state and the resolved server endpoint.
- «О сертификате» — reuses `ui/certificate_dialog.CertificateDialog` with the
  peer certificate; a message box when no certificate is available.
- «О сервере» — `ui/server_info_dialog.ServerInfoDialog` asks
  `core/server_features.collect_server_features(client)` for the account
  domain's `disco#info` features, the account's **bare JID** features (PEP,
  stanza IDs, bookmark/avatar conversion), the conference and HTTP-upload
  components (`discover_conference_service` / `_http_upload_service`, the
  latter's `max-file-size`), the domain's ad-hoc command list (XEP-0401), the
  raw `<stream:features>` namespaces (`_StanzaXMPP.stream_feature_ns`), the
  negotiated SASL mechanism and the server identity/software (XEP-0092), then
  marks the preset `SERVER_XEPS` list
  (XEP-0045/0050/0054/0059/0060/0077/0092/0163/0191/0198/0199/0202/0215/0237/
  0258/0280/0313/0352/0359/0363/0386/0388/0398/0401/0402/0411/0490) supported or
  not (green/red) via the pure `evaluate_server_xeps(context)`. XEP-0163 uses
  the account's `pubsub`+`publish-options` (ejabberd does not announce
  `#pep`), XEP-0402 the `#compat`/`#compat-pep` features, XEP-0401 the ad-hoc
  commands and XEP-0490 only `urn:xmpp:mds:server-assist:0` (its `displayed:0`
  node is a client PEP feature). The same dialog shows the XEP-0157 server
  contact addresses: `parse_server_contacts` reads the
  `http://jabber.org/network/serverinfo` data form from the domain's
  `disco#info` (falling back to the node query) and renders a «Контакты
  сервера» group above the table, values as clickable links (`xmpp:` ones
  emitted via `ServerInfoDialog.contact_uri_clicked` → `MainWindow._on_xmpp_uri`).
- «О кэше» — `ui/cache_dialog.CacheDialog` lists the media previews, avatars,
  map tiles, the vCard metadata file, the discovery file, the roster cache, the
  Chromium HTTP cache and the whole local message history with their sizes and
  a total; every row has a «Очистить…» action with its own confirmation. The
  roster cache is kept absent for the session (`_roster_cache_cleared`) and
  recreated at the next login; clearing the history wipes the SQLite/JSONL
  store, resets the local unread/read state and clears every open tab (the
  server archive is untouched). Rows are single-line (the hint elides, its full
  text is the tooltip) with `ResizeToContents` row heights re-fitted on the
  first show, and the clear action is a flat icon button (`process-stop.png`,
  its tooltip is the row's warning) in the OMEMO manager style. QtWebEngine is never imported just for the
  dialog: its HTTP cache is cleared through the profile when already loaded,
  otherwise the standard `QtWebEngine/Default` cache directory is removed.

### 5.6 Privacy Lists & Blocking (XEP-0016 / XEP-0191 / XEP-0377)

Preferences → Connection → «Подключение» has two buttons, gated on the account
domain's `disco#info` (`client.supports_privacy`/`supports_blocking`/
`supports_reports`, cached by `refresh_server_features` at `session_started`;
optimistic until the probe returns):

- «Списки приватности» (`ui/privacy_lists_dialog.py`) — the active-list and
  default-list selectors (changing them sends `<active name=…/>` /
  `<default name=…/>`, an empty name clearing it; per XEP-0016 the default
  applies when no active list is set), the list editor (create/rename/delete)
  and the localized rules of the selected list with priority arrows and
  add/edit/delete/apply; the editor opens on the effective list (active, else
  default, else the first one). `ui/privacy_rule_dialog.py` edits
  one rule: `jid`/`group`/`subscription`/`*` × `deny`/`allow` ×
  `message`/`iq`/`presence-in`/`presence-out` (none = all). The
  `jabber:iq:privacy` XML is parsed/built by `core/privacy.py` (raw IQs, since
  slixmpp's `xep_0016` writes `presence-in` for `presence-out`).
- «Заблокированные контакты» (`ui/blocked_contacts_dialog.py`) — the XEP-0191
  blocklist: list/add (roster completion or an arbitrary JID)/unblock/report.
  The JID selector starts with an empty entry (no roster contact is selected
  by default), followed by the roster JIDs as suggestions; after a successful
  block it returns to that empty entry.
  The list is read with `get_blocked()` and its items parsed from the raw XML
  (`_block_items`), so it works with slixmpp 1.10 (`get_blocked`, set of JIDs)
  and 1.17 (iterable items); the same parsing handles the `blocked`/`unblocked`
  pushes. Reports are offered whenever blocking is supported, because servers
  that process reports often do not announce `urn:xmpp:reporting:1`.

The roster contact context menu (non-conference, between «Повторить запрос
авторизации» and «Очистить историю») offers a checkable
«Заблокировать»/«Разблокировать» (XEP-0191 `urn:xmpp:blocking`; blocked
contacts are struck through via `UserItem.blocked` /
`RosterWidget.set_blocked`) and «Пожаловаться» (`ui/report_dialog.py` → a
spam/abuse reason + optional comment → `client.report_contact`, which sends a
XEP-0377 `<block><item><report reason=…><text/></report></item></block>` and
therefore also blocks the JID). Server pushes (`blocked`/`unblocked`) and the
local operations emit `blocklist_updated`, refreshing the roster.

### 5.7 Service Browser Info Dialog (`ui/service_browser.py`, `ui/service_info_dialog.py`)

The service browser's server-load button is «Обзор»; an `info.svg` tool button
next to it opens `ServiceInfoDialog` for the selected tree node (or the combo
server when nothing is selected), non-modally. It has three tabs and one
«Копировать» button that copies the active tab:

- «Информация» — «Сущность» (the `disco#info` identity `category / type` from
  `service_details`), «Версия сервера» (XEP-0092 `get_entity_version`),
  «Статистика» (XEP-0039: `client.get_server_stats` first asks which statistics
  are supported, then requests their values) and «Аптайм» (XEP-0012
  `client.get_server_uptime`, `jabber:iq:last`); each block is queried only
  when the service announces the matching feature, otherwise «не
  поддерживается».
- «Возможности» — the announced `disco#info` features mapped by
  `server_features.describe_features` to `XEP-XXXX: Name` (a curated exact +
  prefix map), unknown namespaces shown verbatim.
- «Контакты» — the XEP-0157 contact addresses (like the server info dialog);
  `xmpp:` links are forwarded through `ServiceBrowserDialog.xmpp_uri_requested`
  → `MainWindow._on_xmpp_uri`.

Gateways (transports): an explicitly added no-`@` JID is shown in «Сервер»
immediately and classified via `discover_service_info` (any advertised
identity with `category == "gateway"`); only a gateway is cached in
`transports.json`, while
a non-gateway stays in the profile's `servers.json`. `AddContactDialog` lists
only those added transports in its service selector
(`gateways=[(name, jid)]`, and can be opened with `preselect=<jid>`) so a contact
can be added through a transport, and the service in-band registration dialog
(`ui/registration_dialog.py`, XEP-0077) wraps its form in an inner container so
`fit_dialog_to_content` sizes the window to the form (no scrollbars).
`JabberClient.send_directed_presence(to, type, status, priority)` sends a
directed available/unavailable presence to connect/disconnect a transport (used
by the Transports tab). A transport chat tab gets its status icon from
`MainWindow._contact_show()`, which checks the transport roster when the JID is
absent from the ordinary roster.

## 6. Login Form (`ui/login_widget.py`)

Widgets (top to bottom):
- Logo image (from `resources/images/scalable/apps/stanza-im.svg`)
- **«Выбрать профиль» group**: a header label, then a row with the profile
  selector (`QComboBox` of the stored profiles), an `ok.png` apply button
  (`_apply_profile`) that loads the selected account into the config and the
  form (`profile_applied(jid)`), and a `system-users.png` button that opens the
  profile manager (`profiles_requested`); `refresh_profiles()` rebuilds them
- **Credentials group**: JID input (`QLineEdit`, placeholder "user@server"),
  password input (echo=Password), "Save password" / "Auto connect" checkboxes
  (the latter enabled only when save is checked), the Connect button (default,
  triggers on Enter in JID/password) and the "Create account" link, then the
  info/error label
- **Status group** (bottom): status combo (`QComboBox`): Online, Chatty, Away,
  XA, DND (with icons); it takes the row's stretch so it fills the width

The logo/profile group is anchored to the top and the status selector to the
bottom; two equal stretches around the credentials group keep it vertically
centered as the window resizes. `showEvent` focuses the Connect button. Signal:
`login_requested(jid, password, show)`.

### 6.1 Config Integration

- On startup, `_load_config()` prefills JID, password (if saved) and
  auto-connect checkbox from `config.toml`
- On connect, `_save_config()` writes lasted JID / password / status / flags
- `should_auto_connect()` — auto-connect on launch

### 6.2 Connection Flow & Security

On `login_requested(jid, password, show)` MainWindow builds a `JabberClient`
from `connection.*` (resource mode, priority, TLS/STARTTLS mode, account proxy)
and runs `connect_async()`:

- "Только TLS"/"Предпочитать TLS" resolve `_xmpps-client._tcp`; "Только TLS"
  aborts with `login_tls_only_unavailable` when the record is missing.
- "Шифровать соединение = Всегда" aborts with `login_tls_required` when the
  server does not offer STARTTLS.
- Errors are shown on the login page and in the tray, and written to the
  console / the `-l` log file (`stanza-im.<host>.log` by default,
  `--log-suffix`/`STANZA_LOG_SUFFIX` to override).
- With XEP-0198 enabled a dropped stream is resumed (`stream_resumed`); the UI
  shows "Переподключение…" → "Соединение восстановлено" instead of
  "Disconnected" while resumption is possible.

### 6.3 Roster Events (client → UI)

The XMPP client emits diff-based roster events:

| Event | Description |
|-------|-------------|
| `roster_received(items)` | Initial roster download finished |
| `roster_item_added(item)` | New contact (subscription change) |
| `roster_item_removed(jid)` | Contact removed |

Presence is aggregated per **bare JID** across resources — best `show` wins
via `SHOW_ORDER`; empty/`available` normalized to `"online"`. `_on_presence`
listens on the generic `presence` event rather than `presence_available`:
slixmpp folds a bare `<show>` value into the presence `type`, so a transport
presence carrying `<show>away</show>` without a `type` arrives as
`presence_away`; such show-based types are handled as available, while the
service types (`subscribe`/`subscribed`/`unsubscribe`/`unsubscribed`/`probe`/
`error`) are ignored.

The roster is cached across sessions for **XEP-0237 roster versioning**
`core/roster_cache.py` → `$XDG_DATA_HOME/stanza-im/<jid>/roster/<account>.json`,
0600; a Unicode account name gets a short SHA-1 suffix and the payload carries
its account, so two such accounts never share one file). `_seed_roster_cache()` (the start of `_on_session_start`, before
`request_roster`) loads it lazily and preloads `client_roster` and its
`version`; it also mirrors the snapshot into `JabberClient.roster`, so the
roster diff does not treat cached contacts as newly added and the UI does not
render a second row for each. The request then carries the cached `ver`, and an
unchanged roster is answered with an empty result that keeps the seeded list. Every
`roster_update` schedules a debounced rewrite (`_schedule_roster_save`, 1 s)
and `flush_roster_cache()` runs on quit. A missing/corrupt cache falls back to
the full fetch. slixmpp's `basexmpp._handle_available`
(`roster[pres['to']][pres['from']]`) creates a pseudo roster item for a room's
own presence; `JabberClient._known_rooms` filters those JIDs out of
`get_roster_snapshot`/`get_roster_state` and `_seed_roster_cache`, so rooms are
never shown as contacts nor cached.

### 6.4 Account Registration (`ui/account_registration_dialog.py`, XEP-0077)

Opened from the login window's "Создать аккаунт" link (`register_requested`) or
the icon-only button next to the Jabber ID in Preferences → Connection
(`register.png`). Step 1 collects the server — an editable combo whose
suggestions come from `resources/servers.txt` (one domain per line, `#` and
blank lines ignored; `include/constants.SERVERS_FILE`) — plus connection
settings mirroring Preferences → Advanced: "Specify host and port" (enabling
Host/Port), "Connection" (`tls_mode`, default `prefer`) and "Encrypt
connection" (`starttls_mode`, default `always`), and a proxy group
(`proxy_mode`/`proxy_host`/`proxy_port`). "Далее" builds a throwaway
`JabberClient` with those settings and calls
`JabberClient.connect_for_registration()`, which unregisters the SASL feature
and waits for `stream_negotiated`; the dialog then fetches the server's
registration form with `get_registration_form(server)` (a connection failure
shows "Could not connect", a form-fetch failure shows "server does not offer
registration"). Step 2 renders the form (`DataFormWidget`/`LegacyFormWidget`)
with "Зарегистрировать"/"Отмена". A read-only URL field (`text-single` whose
value is an `http(s)` URL, e.g. the CAPTCHA URL) is shown as a clickable link
only — no editable input, the link text is the field label (falling back to
`captcha_open_oob`), the URL is the tooltip, and the value is submitted
unchanged; a `fixed` field without a label spans the whole row. The dialog is
sized to the form (`fit_dialog_to_content`, deferred after the form is built
and re-run on `DataFormWidget.media_ready`; it measures the live inner widget
because `QScrollArea` caches its size hint, and clamps to the screen, the
`QScrollArea` providing scrolling only when the content exceeds it). On success
the dialog opens
`RegistrationResultDialog` showing the Jabber ID, the password and the
encryption/proxy details ("Копировать" copies the summary, "Применить" applies,
"Закрыть" discards). Only "Применить" writes
`jid`, `password`, `save_password=true` and the `connection.*` settings into
the shared `Config` and emits `registered(jid, password)`; `MainWindow`
prefills the login form (`LoginWidget.prefill`), returns to the login page,
re-applies the settings and closes the Preferences window when it was open. The
login widget shares `MainWindow._config` (passed into `LoginWidget`), so a
later `save()` cannot revert the newly written sections. The dialog also takes
`store_account` (default `True`): with `False` (used by the profile manager) it
does not touch the config and only returns the new account through
`result_profile()`.

### 6.4.1 Easy Onboarding (XEP-0401 / 0379 / 0445)

`ui/invite_dialog.py` creates invitations through the server's XEP-0401
ad-hoc commands (`urn:xmpp:invite#invite` and `#create-account`), presenting
the returned `uri`, optional `landing-url` and `expire`/`expiry`; the
invitation-type radio rows carry aligned info icons whose multi-line tooltips
match the radio labels. When the
invite command is absent the user invitation falls back to a client-generated
XEP-0379 token in `core/pars_tokens.py` (one use, seven days, profile-local
0600 JSON). `xmpp:` URIs from argv or the login page's invitation field open
`ui/easy_onboarding_dialog.py`, which offers an existing login, XEP-0445
pre-authenticated registration on the inviter's server, or registration on
another server. `AccountRegistrationDialog` sends the preauth IQ before the
XEP-0077 form and locks a predefined username; successful onboarding
registration auto-logs in. Existing accounts use `AddContactDialog` and send
the PARS token with the subscription request. Incoming PARS requests are
auto-approved only for locally issued tokens; unknown tokens fall back to the
normal approval flow. Server-generated invitations are handled by the server.

`stanza_im/single_instance.py` forwards `xmpp:` URIs to the running process
through a per-user `QLocalServer`; `app.py` extracts them from argv and queues
them in `MainWindow.enqueue_uris`. `tools/install_desktop.py` generates and
installs a user desktop entry (`Exec=… %U`,
`MimeType=x-scheme-handler/xmpp;`) and the icon, then registers the scheme
with `xdg-mime`.

### 6.5 Profiles (`core/profiles.py`, `ui/profiles_dialog.py`)

A **profile** is one account; its name is the Jabber ID. The registry is JSON
at `$XDG_CONFIG_HOME/stanza-im/profiles.json` (0600), one `Profile` per account
(`jid`, `password`, `save_password`, `override_host`, `host`, `port`,
`tls_mode`, `starttls_mode`, `proxy_mode`, `proxy_host`, `proxy_port`). The
active account's values also live in `config.toml`; `apply_to_config` writes a
profile back into it. `profiles.set_active(jid)` selects the per-account data
directory (see §4) and closes the pooled history connections.

The Actions menu's «Профили» opens `ProfilesDialog`: the available profiles on
the left (the active one in bold) and «Создать»/«Применить»/«Удалить» on the
right, with a separate «Закрыть» button at the bottom.

- «Создать» → `ProfileSourceDialog` with «У меня уже есть учетная запись»
  (`ExistingAccountDialog`: JID, password, optional host/port, encryption and
  proxy) or «Зарегистрировать новую учетную запись»
  (`AccountRegistrationDialog` with `store_account=False`). The resulting
  `Profile` is only **added** to the list (`profiles.upsert`).
- «Применить» emits `activated(jid)` and reloads the list (the bold row follows
  the newly active profile); `MainWindow._activate_profile` writes the
  profile to the config, selects its data directory, reloads the unread
  counters and — while a session is open — asks for confirmation
  (`profiles_activate_question`) before logging out and signing in to the new
  account. A profile without a stored password only fills the login form.
- «Удалить» → `ProfileDeleteDialog` asks whether to delete the profile's data
  too (`profiles.delete_data` removes `<DATA_DIR>/<jid>`) or only the list
  entry (`profiles.remove`).

A manually typed account is upserted into the registry on login; its password
is stored only when «Сохранить пароль» is checked. [`tests/test_profiles.py`]

### 6.6 Authentication errors

An empty Jabber ID/password is rejected on the client with
`login_credentials_required`. A server SASL failure arrives as slixmpp's
`failed_auth` event; `JabberClient._on_auth_failed` forwards the failure
`condition` (`auth_failed(condition)`) and `MainWindow._on_auth_failed` shows
`login_bad_credentials` for `not-authorized`, otherwise the generic
`login_auth_failed`, then returns to the login page.

## 7. Roster (`ui/roster_widget.py` + `ui/roster_style.py`)

### 7.1 Data Model

```python
@dataclass
class GroupItem:
    name: str
    expanded: bool = True
    online_count: int = 0
    total_count: int = 0

@dataclass
class UserItem:
    jid: str
    name: str
    group: str
    status: str = "offline"
    status_message: str = ""
    icon_key: str = "offline"
    avatar_path: str | None = None
    unread_count: int = 0
    unread_mentions: int = 0
    mood: str = ""
    meta_parent_jid: str | None = None
```

### 7.2 Rendering

Custom `paintEvent()` draws all items. No child widgets.

**Group header**: Background stripe (AlternateBase), expand/collapse arrow,
bold group name, online/total count "(3/7)" on the right.

**User item**: Status icon (16×16) + avatar placeholder (24×24) + name (bold) +
status message (italic, gray, truncated to 40 chars) + unread badge (red rounded rect,
labelled `N` — or `N / M` when the conversation has M unread messages naming our
own nickname, `RosterStyle.badge_text`)
+ PEP mood/activity icons (16×16 each). The name/status are drawn with the
+roster font (the badge sets a small bold font temporarily and restores it, so
+its size never leaks into the contact row). The icons appear between the name and the
badge (visible order: name, mood, activity, badge, avatar) when the contact has a
current XEP-0107 mood / XEP-0108 activity (`UserItem.mood`/`activity`, fed by
`MainWindow._on_contact_pep_updated` and seeded in `_add_roster_item` from
`client.pep_data`). Their artwork is the same icon set as the bottom-bar
mood/activity picker (`pep.mood_icon_path`/`pep.activity_icon_path`).
A client icon (16px, from the contact's XEP-0115 `caps_node` via
`include/clients.py`) is drawn right after the avatar, before the badge/mood/
activity (`UserItem.client_icon`, `JabberClient.client_icon`). Each element is
togglable from Preferences → Appearance → Roster
(`appearance.roster_show_avatars` / `roster_show_activity` / `roster_show_mood`
/ `roster_show_clients`, all default `true`):
`MainWindow._apply_roster_options` → `RosterStyle.set_options` gates them live
without relayout. The contact tooltip marks each resource line with the client
icon before the resource name (`<img …>&nbsp;<b>resource</b> — Client: …`),
prefixes its «Mood»/«Activity»/«Now playing» lines with `pep.mood_icon_path` /
`pep.activity_icon_path` / `pep.tune_icon_path`, and shows the roster
subscription (`client.subscription(bare)` → `privacy_sub_*`) under the JID. The
A PM row (`room/nick`) uses the participant name/status/avatar directly (not
`get_contact`, which would pick the room avatar), lists the source conference
JID and the participant's real JID when known, and the popup re-arms its
delayed show while the pointer stays in the same row.
The vCard "Status" tab carries the same `subscription` field and, for an **offline**
1:1 contact, its last activity (XEP-0012): `MainWindow._request_last_activity`
queries `client.get_last_activity(bare)` (raw `jabber:iq:last`) and merges
`last_seen` (absolute `YYYY-MM-DD HH:MM` of `now − seconds`) and `last_status`
(the `<query>` text) into the dialog.

Dynamic height: at least 32px without status message, at least 52px with;
the actual row height grows with the roster font metrics. The name/status are
drawn by baseline using the visual letter body (`capHeight` when the string
contains an upper-case letter or digit, else `xHeight`): without a status the
body centre is the status-icon centre; with a status the name body top is the
icon top and the status body bottom is the icon bottom. Descenders/ascenders
therefore stay outside the alignment; `RosterWidget.setFont` recalculates the
font-dependent heights.

The roster typeface is taken live from `appearance.roster_font` /
`roster_font_size` (empty/0 = Qt default) and applied to the same QPainter
pass by `MainWindow._apply_roster_font` — no relayout/rebuild. Ctrl+wheel over
the roster changes only the size (`RosterWidget.wheelEvent` →
`roster_font_zoom_requested`).

The roster background and the group-header stripe are colorized per
`appearance.roster_bg_color` / `appearance.roster_group_bg_color`
(`RosterStyle.set_colors`): an empty value uses the application palette
(`QPalette.Base` for rows, `QPalette.Window` for group headers); an explicit
hex value is fixed and gets a contrast-derived text colour. `paintEvent` first
fills the whole item area with `fill_color()`, and `paint_group` draws its
stripe with `group_fill_color()`. `MainWindow._apply_roster_colors` also colors
the roster widget's viewport palette so the area below the last contact
matches. `Config.load` migrates the old forced-light defaults (`config_version
< 1`) to the empty/system values.

Groups sort case-folded, but `RosterWidget.set_trailing_groups` (set by
`MainWindow` to the conferences group, `roster_group_conferences`, the server
group `roster_group_server`, the private-messages group
`roster_group_personal_messages`, and the session-only
`roster_group_not_in_list`) forces those groups after all contact groups, and
`set_leading_groups` (set to the self-contact group, `roster_group_self`)
forces it before them. Contact roster updates are partial:
`JabberClient.update_contact` forwards only explicitly given `name` and/or
`groups` to slixmpp's `update_roster`, which fills omitted fields from the
current roster item; renaming therefore keeps groups and a group move keeps the
nickname (explicit `name=""`/`groups=[]` clears them). No extra full roster GET
follows: the server roster push directly reconciles only the affected JID's
rows against `MainWindow._roster_snapshot` (other `UserItem` objects and cached
avatars are preserved; unchanged pushes are no-ops; full rebuild only on first
load). Rows get cached avatar files immediately; the initial vCard prefetch is
one-time, and `_refresh_avatar` invalidates only that avatar's scaled cache via
`RosterStyle.invalidate_avatar(path)`. [`tests/test_roster_incremental.py`]
An unknown 1:1 peer that messages us while absent from
the XMPP roster gets a session row in «Не в списке» (offline icon), including a
service JID without `@`; its context menu offers «Добавить в список», reusing
`AddContactDialog` with the JID and localpart prefilled. An explicitly added
server JID moves to the virtual «Сервер» group; a gateway answer moves it to
Transports. A bare service JID left in an old roster/cache is not shown as an
ordinary contact and stays in «Не в списке» until explicitly added. The
«Не в списке» row is removed once the JID enters the roster and is kept until
logout otherwise.

Those groups hold a row **computed by the app** rather than a real
contact group, so they are excluded from the group pickers and from
roster sharing (`_virtual_roster_groups()`) and are never persisted into the
known-contacts registry. The account's own JID (a self-contact the server may
return in the roster) is never rendered as an ordinary contact
(`_add_roster_item` skips `client.jid_str`); it is shown on demand as a single
virtual «Свой контакт» row by `MainWindow._sync_self_roster` when
`appearance.roster_show_self` is on. A conference renders as one row per joined
room (`MainWindow._sync_conference_roster`). A **MUC private message** is
always keyed by `room/nick` (the occupant identity in every room type; the real
JID is metadata for the status/avatar/vCard, and a room PM relayed from the real
JID is mapped back by `JabberClient._room_pm_occupant`), so it gets its own row
in the private-messages group. The row is created only when a message is
actually exchanged (`MainWindow._sync_pm_roster` from the incoming path and
`_note_pm_message` from an outgoing send); merely opening the participant's chat
only registers the target (`_pm_targets`). The row can be hidden again with
«Убрать из личных сообщений» (`_remove_pm_row` — session only, tab and history
stay). The tab's status/avatar come from the participant data
(`_apply_pm_presence`, `ChatWidget.set_peer_avatar`), its feature set is the
occupant one (`ChatWidget.set_pm_mode`: no Jingle calls/whiteboard/P2P files
and no attention/OMEMO buttons; HTTP Upload, text, reactions, reply and the
participant profile stay), and its vCard button uses
`_show_muc_participant_profile` (a participant card never gets `?join` on copy).
When the participant is absent the tab is offline and
`ChatWidget.set_pm_peer_available(False)` shows a persistent «участник покинул
конференцию» banner and disables Send until the occupant returns. The PM
context menu (`_build_pm_menu`) offers
open chat, vCard, history, send file (HTTP Upload), add to contacts (real JID
known, not a contact), invite/send contact (real JID known), mark read, clear
history and remove the row. A normal 1:1 chat with the same user stays a
separate conversation. The row lives for the
whole session (cleared only on logout by `_reset_account_ui`); an occupant who
leaves the room is shown **offline**, and a full roster refresh restores the
rows through `_sync_all_pm_roster` (called after `_rebuild_roster`). The group
shows the usual online/total count.

### 7.3 Interactions

| Action | Trigger |
|--------|---------|
| Expand/collapse group | Left-click on group header |
| Select contact | Left-click on user item |
| Clear selection | Left/right-click on empty roster space |
| Open chat | Double-click on user item |
| Context menu | Right-click on user item (opens once via `contextMenuEvent`) |
| Search | Text in search input (filters by name/jid) |
| Keyboard: Enter | Open chat for selected contact |
| Keyboard: Delete | Context menu for selected contact |

Context menu differs for conferences (items in `_conference_roster` /
`_muc_self_nicks`): «Переименовать», «Группа» and
«Повторить запрос авторизации» are hidden, and «Удалить контакт» becomes
«Покинуть конференцию» (`ctx_leave_conference`) which leaves the MUC
(`_on_muc_leave`) and closes its tab. The conference menu also carries
«Скопировать адрес конференции» (`conference_copy_join`) directly below
«История переписки», and its «Звонок» submenu starts a Muji conference call
(`_join_muji`) instead of the 1:1 Jingle call, enabled only when aiortc is
available (`client.rtp_calls.available`). The 1:1 «Звонок» is gated on the
peer's XEP-0115 caps (`supports_calls`); a caps entry lacking a call feature is
verified with a live `disco#info` (`_load_caps_from_disco`, unioned in, once per
resource via `_caps_verified`), because slixmpp caches caps by the verification
string alone and a peer sharing our caps node can inherit our own cached set;
`contact_caps_info[full_jid]` (features, identities, node, raw XML, source)
feeds `resource_caps` and the vCard's client-features viewer;
`JabberClient.__init__` also recomputes our own caps (`update_caps`) after the
full disco is registered. For a non-conference contact the menu
carries «Пригласить в» (`ctx_invite_to`) — a submenu of the conferences we are
currently in (XEP-0249): picking one calls
`client.send_muc_invite(target, room, reason, password)` (the room password is
included when known) and shows a tray notice; the entry is hidden when we are in
no conference. The MUC participant context menu offers the same submenu for a
participant with a visible real JID, excluding the room that participant is
already in. An incoming invitation opens `IncomingInviteDialog`: the inviter is
rendered as `nick (jid)` (the nick resolved from the room's occupants or the
XMPP roster, the real inviter taken from the XEP-0045 `<invite from>` when the
room relays the invitation), and a relay that names no inviter falls back to
`muc_invite_received_unknown`. An invitation stanza (the XEP-0249 shape and the
XEP-0045 mediated shape, `<x xmlns='http://jabber.org/protocol/muc#user'><invite
from='…'/></x>`) is never rendered as a chat message — `JabberClient._on_message`
drops it from `message_received` — and is surfaced only as the prompt plus an OSD
notification. Transport invitations are controlled by
`chat.transport_invite_display`: `events` (default) adds a row with Join/Ignore
to the Events tab, `ignore` drops them, and `full` keeps the OSD + dialog.
Ignore keeps the row marked ignored; contact invitations are never filtered.

### 7.4 Strategy Pattern

`RosterStyle` is pluggable via `set_style()`. The default renderer handles
avatar, name, status icon, status message, unread badge.


### 7.5 Roster Item Exchange (XEP-0144)

- An incoming `<x xmlns='http://jabber.org/protocol/rosterx'/>` message (its
  own `MatchXPath` handler for the bodyless case, plus guards in `_on_message`
  and `_on_carbon_received`) is parsed by `parse_roster_exchange` into
  `{action, jid, name, groups}` rows (`action` defaults to `add`) and emitted as
  `roster_exchange_received(from, items, body)`.
- `MainWindow._on_roster_exchange` opens the modal `RosterExchangeDialog`: a
  three-level `QTreeWidget` — action (`Add`/`Modify`/`Delete`) → group
  (`No group` when absent) → `jid (name)` — where the parent rows are
  auto-tristate and the leaves are checked by default. `selected_items()`
  returns one row per JID with the checked groups.
- `JabberClient.apply_roster_exchange` follows XEP-0144 §3: `add` merges the
  suggested groups into the current ones (sending a subscription request for a
  new contact), `delete` removes only the suggested group while other groups
  remain (otherwise removes the contact), `modify` only touches an existing
  item; the roster is re-requested afterwards.
- Sending: a non-conference contact's roster context menu has "Send contact…"
  (`_on_send_contact`), which picks recipients with `ShareDialog` and calls
  `client.send_roster_exchange(jid, items, body)` — a `<message type='chat'>`
  with the rosterx payload and a readable body fallback. The feature
  `http://jabber.org/protocol/rosterx` is advertised in disco.

### 7.6 Presence Subscription Requests

- slixmpp's `auto_authorize`/`auto_subscribe` roster defaults are disabled in
  `JabberClient.__init__`, so no incoming request is approved before the Events
  UI. An incoming `<presence type='subscribe'/>` is handled by
  `JabberClient._on_subscription_request`: a peer already subscribed
  (`to`/`both`) is auto-approved; otherwise it is emitted as
  `subscription_requested(jid, nick, name, groups)` (the nickname read from a
  raw `<nick>` element) and shown in the **Events** tab as a
  `_SubscriptionRequestRow` with «Разрешить»/«Отклонить» buttons.
- `client.approve_subscription(jid)` sends `subscribed` and, when `to` is still
  missing, also a `subscribe` (so transports end up with a `both` subscription,
  which is what makes their presence reach the client); `reject_subscription`
  sends `unsubscribed`.
- An incoming `unsubscribe` is auto-answered with `unsubscribed` and surfaced as
  an event; an incoming `unsubscribed` emits `subscription_cancelled(jid)`.
  Handlers log `SUB[...]`.
- The Events list is kept in memory (lost on restart), newest first (new rows
  are inserted at index 0), and a decision does **not** remove the row:
  `_mark_event_for_jid` hides the buttons and shows «Разрешено»/«Отклонено» so
  the search box stays useful.
- The contact context menu carries a subscription submenu
  (`_build_subscription_menu`) built from the current subscription and the
  roster `ask`: Request subscription (`subscribe`, `arrow-up.svg`), Send
  subscription (`subscribed`, `arrow-down.svg`, only while `ask='subscribe'`)
  and Remove subscription (`unsubscribe`, `remove.svg`).

## 8. Chat Window (`ui/chat_window.py`)

### 8.1 Modes

`appearance.interface_mode` selects how conversations are hosted:

| Mode | Behavior |
|------|----------|
| `separate` (default) | Standalone `QMainWindow`; hidden while it has no tabs. |
| `unified` | The `ChatWindow` is embedded as a child widget (`Qt.Widget`) in a horizontal `QSplitter` on the roster page, beside the contact list. |

The mode is applied live: `MainWindow._apply_interface_mode` (called from
`_on_settings_applied`) reparents the chat between the top-level window and the
splitter. `ChatWindow` gained an `embedded` constructor flag plus
`set_embedded()`; when embedded it suppresses title/geometry handling and the
show/raise/activate calls and emits `attention_requested` instead, so
`MainWindow._raise_chat_area` raises the main window. Default: `separate`.

### 8.2 Tab Management

- Custom `_TabBar` with middle-click close and mouse-wheel cycling
- Close button in corner widget
- Tab tooltip shows full JID
- `Ctrl+1..9` for direct tab access (Phase 2)
- `Ctrl+Tab` / `Ctrl+Shift+Tab` for next/prev (native Qt)
- Tab label: display name (MUC: prefixed with room icon)
- Ctrl+PgUp/Ctrl+PgDown cycle tabs; Ctrl+1..9 selects a tab and Ctrl+W closes
  or leaves it.
- Esc on a conference collapses it back to the roster **without leaving it**:
  the tab is removed but the room stays joined (`ChatWindow._on_escape` →
  `close_chat`, no `muc_leave_requested`); other tabs keep the window open,
  it hides only once the last tab is closed.
- For 1-on-1 chats Esc and Ctrl+W both close the tab; for MUCs Ctrl+W is the
  equivalent of "Leave conference" (with `muc_confirm_leave` when enabled).
- Closing the current tab returns to the previously active live tab from an
  MRU activation history (`ChatWindow._tab_history`), not Qt's neighbour by
  index: opening a new tab D from B (even when appended after C) and closing D
  restores B; nested closes walk back through earlier active tabs. Closing an
  inactive tab leaves the current tab active; with no live history the
  adjacent fallback remains. `close_all()` skips intermediate focus/bind work
  and clears the history; the shared QML scene (inside its stable wrapper)
  moves to the restored tab.
- The tab-bar context menu offers «Скрыть» for every conversation (a MUC tab
  closes without leaving, like Esc) and «Покинуть конференцию» for conferences
  (the confirmed `_close_tab` leave path). Dragging a tab only updates
  `_tab_order`; a `currentChanged` that keeps the same conversation does not
  re-run focus/tail/unread work. Focusing a read chat only mirrors its
  counters — unchanged unread/mention/reaction values and the window title are
  not re-pushed, so a fast switch does not touch the tab text or in-page
  buttons. The tail query, JS viewport poll and visible-unread reconciliation
  run for unread/history-sync chats; a hidden tab's stored tail waits for its
  next focus, and the first scroll poll after `showEvent` is deferred.

### 8.3 Tab Lifecycle

| Event | Action |
|-------|--------|
| Open chat | Create `ChatWidget`, add tab, focus input |
| Close tab | Remove tab, `ChatWidget.detach()` (stops the typing timer + view scroll poll, drops the Python history copies) then `setParent(None)` + `deleteLater()`; a removed `QTabWidget` page stays parented and would otherwise leak its `QWebEngineView`/page |
| Last tab closed | Hide window |
| New incoming message | Create tab if needed, add message, blink tray |

Per-tab memory is bounded: `ChatWidget` keeps at most `_HISTORY_MAX` (5000)
history rows, `_MESSAGES_MAX` live rows and `_STATUS_MAX` (300) status lines,
and the WebEngine DOM trims to `ChatView._MAX_DOM_MESSAGES` (500) message nodes
(oldest first); everything older stays in SQLite/MAM and is re-fetched through
the history paging menus.

Bulk roster rendering uses `RosterWidget.begin_batch()`/`end_batch()`: contacts
are appended without per-row sort/height/repaint work, and the roster is sorted,
measured and repainted once at the end. The cached roster and the server roster
are compared by a normalized key, so an identical server answer reuses the
already-rendered rows instead of clearing and rebuilding them; `known_contacts`
is updated once per rebuild with `update_many()`.

Cold tabs are additionally suspended: after `chat.idle_unload_minutes`
(default 10, `0` = off) `MainWindow._maybe_suspend_tabs` unloads a tab that is
not current/previous, has no unread message and saw no recent activity; `ChatWidget.suspend`
frees the `ChatView`/WebEngine page and swaps in a `_NullView` stub. For QML
the view is unloaded first (`shutdown()` disconnects the bridge, clears the
QML context/root and calls `setSource(QUrl())`) and the retired `QQuickWidget`
is deleted after 250 ms, so its destruction does not overlap a new view's
creation; on
activation `resume` schedules **one** deferred render (`_resume_render_timer`,
80 ms) that an unread tab's history load replaces, and the window-level setters
(passive font/options/hats/colours/radius) are idempotent, so returning to a
tab no longer rebuilds the chat 3-4 times and the participant list for nothing.

`memstats.ui_snapshot()` also feeds the `-m` QML/chat diagnostics (QML item/
text/edit/image/loader counts, model rows, ListView cache settings, avatar/
media data-URI counts and per-chat history/message/user counters); `ChatWidget`
and `QmlChatView` log their create/suspend/resume/destroy lifecycle with RSS
and these counters, so a single run separates active QML, suspended widgets
and Python history.

`MainWindow._maybe_trim_memory` checks the RSS once a minute and calls
`memstats.should_trim`: the heap is trimmed when the process grew by 200 MiB
since the previous trim (at most once per 5 minutes) or by 600 MiB at once;
`_trim_main_process_memory` then runs `memstats.trim_heap()` (`gc.collect()` +
glibc `malloc_trim(0)`, logging `MEM[trim] rss before -> after`) and records
the new baseline. The same trim runs after a tab closes or is suspended.
`app.apply_memory_flags` caps glibc arenas (`mallopt(M_ARENA_MAX, 2)` unless the
environment overrides it) before Qt/media worker threads exist, so freed image
buffers are not retained in per-thread arenas. This returns freed main-process
heap to the OS; the Chromium renderer processes are unaffected.

## 9. Chat Widget (`ui/chat_widget.py`)

Focusing an already-open conversation (`ChatWindow._focus_tab` from a roster double click, a bookmark or a menu) restores a minimized window and activates it (`_raise_window`: `showNormal` + `show`/`raise_`/`activateWindow` in the separate mode, `attention_requested` when embedded), so the user always sees that the chat is already open.

Single conversation tab. Layout:

```
┌─────────────────────────────────────┐
│ Name Label          Status Label    │ ← contact info header
├─────────────────────────────────────┤
│                                     │
│         ChatView (QWebEngine)       │ ← messages
│                                     │
├─────────────────────────────────────┤
│ [Input: QTextPlainTextEdit] [Send]  │ ← input bar
└─────────────────────────────────────┘
```

- Input: `QPlainTextEdit`, max height 60px, placeholder "Send"
- Send on Enter (without Shift), Shift+Enter for newline
- Signal: `message_sent(jid, body)`
- Link clicks restore composer focus: `ChatWidget._open_link` wraps the handler
  in a focus restore, and an external `http(s)`/`mailto` link focuses the input
  before `webbrowser.open`; dialogs opened by a link keep their focus.
- Prepared window: `ChatWidget.load_prepared(entries)` reads the disk
  `chat_render_cache` and `set_history(..., prepared=…)` inserts pre-rendered
  fragments through `ChatView.add_prepared`; the unread divider and delivery/read
  eyes are applied at open, never baked into the cached HTML. The cache holds up
  to **100 chats / 64 MiB** (zlib, LRU) and is invalidated by content refs,
  theme/font settings, avatars and history mutations. A low-priority idle
  warmup (`ui/chat_render_prepare.render_prepared`) prepares up to 20
  unread/bookmarked conversations without WebEngine tabs.
- Jump-to-bottom button (`_JumpButtonMixin`): shown while the view overflows and
  is not at the bottom. It shows the count of incoming, non-own messages that
  arrived while scrolled up (`ChatWidget.add_message` →
  `ChatView.is_scrolled_up` → `note_new_message`), as `▼ N` (capped `99+`); the
  number otherwise mirrors the conversation's roster unread counter
  (`MainWindow._push_unread_to_chat` → `ChatWidget.set_unread_count` →
  `ChatView.set_unseen_count`, called on open/bump/seen/reset), so it ticks down
  as messages are seen. The first click jumps to the first still-unseen message
  (`scroll_to_message(..., highlight=False)`, target refreshed from the local
  block by `ChatWidget._sync_jump_target_from_block`), the second click — or
  reaching the bottom — scrolls to the end and clears the counter, which lives
  until the actual bottom. The QML backend instead keeps a **stable**
  `_unseen_anchor` (the first unread message captured by `seed_unseen`); the
  moving `_unseen_target` refreshed from the seen block never replaces it. A
  click compares `anchor_index` with the visible `lastVisibleIndex`: while the
  viewport is above the anchor it returns to that anchor, while at/below the
  anchor it scrolls to the bottom in one step (the sliding window snaps to the
  source tail first). This makes scrolling back up re-arm the
  anchor jump without a `_jumped_once` step. WebEngine renders the button as
  the in-page `#stanza-jump` div (its click sets `window.__stanzaJumpPress` and
  is relayed by the scroll poll to `_on_jump_clicked`; `bridge.on_jump_clicked`
  is only an optional fast path); the QTextBrowser fallback uses a `QToolButton`
  and cannot target a message, so it always scrolls to the bottom. The `@`
  mention button (left) and the `♥` reaction button (right) are siblings in the
  same centred `#stanza-fabs` row (see the mention and reaction bullets above);
  all three labels are replayed after every page load (`_on_load_finished`) so a
  count seeded before the document existed still shows. The 250 ms scroll poll
  runs only while the view is on screen
  (`hideEvent` stops it, `showEvent` starts it) and while the application is
  active (`poll_allowed`), and skips the last-seen query
  when the view is at the bottom. The visible-ref cache is keyed by scroll Y,
  and the scroll listener is installed before the WebChannel bridge wait, so a
  moved viewport cannot reuse a stale list. The seen update runs when the poll
  is dirty or the scroll offset changed, and a focus/OSD click forces a fresh
  visible-ref read before `_apply_visible_unread`. Near-top paging yields while
  the read-anchor restore is pending, and `on_near_top` fires only for a real
  user scroll (programmatic `scrollIntoView` is marked separately), so prepending
  older rows cannot move the restored anchor. Incoming messages never force a scroll to the
  bottom — only the user's own outgoing messages do — but a message appended
  while that just-requested bottom scroll is still pending keeps following it
  (`_follow_bottom`; an anchor restore still blocks the chase).
- MUC participant sidebar (`_users_list`, a `_ParticipantList` subclass): a
  single click selects a row (highlight only), a double-click opens the private
  chat (`participant_clicked` → MainWindow opens the participant's `real_jid`,
  falling back to `room/nick`), and a left click on empty list space clears the
  selection (`_ParticipantList.mousePressEvent`). Each row shows the occupant's
  status icon and nick on the left, then (when enabled) the occupant's client
  icon (XEP-0115 caps) and the avatar on the right
  (`appearance.muc_show_clients`/`muc_show_avatars`); the participant tooltip
  prefixes the nick with the client icon. The list never scrolls horizontally
  (`ResizeMode.Adjust` + `ScrollBarAlwaysOff`) and a long nick is a `_FadeLabel`
  that clips and fades its right edge into the background (Psi+ style), so the
  status icon, client icon and avatar stay visible; the sidebar width is
  remembered in `appearance.muc_participant_width`. A live search field above
  the list filters the participants by nick (NFKC + case-fold), hides a section
  with no match and reports its count as `matched/total`; a 1:1 tab has no
  search field. Presences are merged
  incrementally (`_sync_muc_users`/`_sync_muc_order`): a row is created once,
  updated in place (show/badge/colour/client/avatar), moved between the
  moderator/participant/guest sections and removed without touching the
  others; the section counters follow. Rows are item widgets: an actual
  removal unregisters the widget with `removeItemWidget` before `takeItem`
  (`_take_muc_item`), while a reorder goes through
  `QListWidget.model().moveRows` in `_sync_muc_order` and never removes the
  item. Reusing a row after `removeItemWidget` is unsafe because Qt schedules
  the detached widget for `deleteLater()`, and the next persistent-editor
  geometry pass then calls `QWidget::show()` on the deleted row (a native
  segfault). A participant's vCard is cache-first:
  `MainWindow._on_groupchat_presence` only enqueues it
  (`client.queue_participant_vcard`), a cached card (3 days) is applied at once,
  the misses are fetched one at a time (2/s, departing occupants skipped; the
  join-time `_seed_muc_chat` uses the same queue), and
  a cached avatar file for `room/nick` is used without any request
  (`_muc_cached_avatar`); the fresh join merge preserves previous cached
  avatars and restores missing ones from disk (or real-JID cache), so cards
  applied before the join are not lost. A fetched card refreshes only that participant's row
  and its messages (`ChatWidget.refresh_participant`; the messages are repainted
  with `refresh_avatar_for_sender(..., force=True)` because the avatar path and
  sender JID stay the same), never the roster or the whole list. A cached card
  whose XEP-0153 photo hash differs from the presence is re-validated once per
  session (the cached avatar is shown until then). The room avatar itself is
  cache-first by bare room JID (`include.avatars.avatar_path(room)`) and a room
  vCard is requested once after a join even for minimized/auto-joined rooms.
  Right-click opens the participant context menu; when the participant's real
  JID is visible it also offers «Пригласить в» (XEP-0249, §7.3).

### 9.1 Slash Commands

- `/me <action>` (XEP-0245): intentionally NOT intercepted — the body goes to
  the wire unchanged (`<body>/me laughs</body>`). Rendering matches the first
  four characters `/me ` only, so `/meshrugs`, `/me's` or a leading space are
  plain messages. Any render path (live, re-render, history pagination, MAM
  prepend) presents such bodies as an italic action line `* sender phrase`
  (`ChatThemeFactory.render_action`, CSS class `.stanza-action`) on the
  WebEngine backend and as an italic rich-text line on the QTextBrowser
  fallback. The sender is the contact name / `Me` for 1-on-1 and the room nick
  for MUC. Tray popups strip the prefix and show `* sender phrase`. The phrase
  still goes through the plain fragment pipeline (escaped, URLs/emoticons
  clickable), but never through XEP-0393 styling.
- `/nick <nick>` (MUC only): intercepted locally — nothing is sent to the
  room. The conference is re-joined with the new nickname using the stored
  room password (`client.join_muc`). Per XEP-0045 §17.1 a room nickname is a
  resourcepart: it must be non-empty (not invisible/whitespace-only), may
  contain `@`, `\` and spaces, but must not contain control characters, `/`
  (the resource separator) or exceed 1023 UTF-8 bytes (RFC 7622). A busy
  nickname reverts to the old one with a `muc_nick_busy` status (user-initiated
  changes never auto-append underscores). Other `/...` commands are not special
  and are sent as-is.

### 9.5 Colorful MUC Nicknames (`appearance.colored_muc_nicks`)

When enabled (default), message senders in groupchats and the participant
sidebar rows are colored per participant. Colors are allocated by a session-only
`NickColorAllocator` (`ui/nick_colors.py`): each participant key — the
`normalize_nick`d nick (Unicode NFKC + whitespace collapse + case fold), bound
to the participant's `real_jid` when present, so the same person keeps one
color across nick spellings and renames to the same JID — gets a stable color.
The color map is built lazily from the currently present roster, so arrivals
receive the first free palette entry and `prune()` releases colors of
participants who left; a re-join may therefore reuse that color. Colors start
from a 15-shade fixed dark palette (maximally distinguishable, dark enough to
read on light chat backgrounds) and continue with a golden-angle HSL sequence
(hue = i·137.508°, s=0.55, l=0.30) for larger rooms.

`ChatWidget._entry_view_kwargs` injects the sender color as `sender_color`,
which `ChatThemeFactory.render_message` substitutes for `%senderColor%` (only
`minimal-mod` uses that placeholder; other skins keep their own styling). The
participant sidebar row label gets a matching inline `color:` stylesheet. 1:1
chats never color senders. Toggling the setting re-renders MUC tabs
(`ChatWindow.set_colored_muc_nicks` → `ChatWidget.set_colored_muc_nicks`, which
re-runs `_refresh_nick_colors` and re-renders messages and the participant
list).

## 10. Chat View (`ui/chat_view.py`, experimental `ui/chat_view_qml.py`)

The module picks one of two `ChatView` classes at import: the WebEngine view, or
a plain `QTextBrowser` fallback when QtWebEngine is missing **or** disabled
(`performance.webengine_mode = off`). The fallback MUST mirror the WebEngine
class's public API (the `add_message` kwarg set incl. `reactions`/`markup`,
`update_reactions`, `shutdown`, `set_media_thumbnail`, `prepend_messages`, …)
because `ChatWidget` calls the same methods on both; `tests/test_fallback_view.py`
forces the web engine off and guards the parity. The fallback keeps undo/redo
disabled and trims its `QTextDocument` to `_MAX_BLOCKS` (500) oldest blocks on
append (mirroring the WebEngine DOM trim); older-history prepends are not
trimmed (they are bounded by `_HISTORY_MAX`). `prepend_messages` inserts each
message as its own block and restores the scroll on the next event-loop turn
(no synchronous `processEvents()`); `_note_bottom` and the near-top report
(`_check_scroll`) are suspended during programmatic scrolls
(render/anchor/prepend) so a transient bottom never marks the conversation read
and a MAM prepend never re-triggers the next page.

### 10.1 QWebEngineView Mode (default)

- Uses `QWebEngineView` + `QWebChannel` for Python↔JS communication
- `_ChatBridge` QObject exposed to JS as "bridge"
- Bridge methods: `on_link_clicked(url)`, `on_ft_accept(sid)`, `on_ft_reject(sid)`
- Messages added via `page().runJavaScript()` — creates div, inserts before the
  typing slot, auto-scrolls
- A permanent `#stanza-typing-slot` (`min-height`) sits at the bottom of `#chat`;
  the typing indicator only changes its `textContent`, so "пишет…"
  appearing/disappearing never shifts the chat
- Typing clears on any non-composing chat state (including `gone`) and is
  re-shown when composing resumes
- Shared `QWebEngineProfile` across all views (memory optimization)

Per-chat text zoom (`chat.text_scale`, default 1.0, clamped to 0.5–3.0 by
`chat_view.clamp_zoom`): Ctrl+wheel calls `set_chat_zoom`, which is re-applied
on every `loadFinished` (the document never resets to 100%). In QML the
`WheelHandler` sends `ControlModifier` steps through
`ChatQmlBridge.zoomStep` to the one shared `QmlChatView`. `ChatWindow`
snapshots the value in `_chat_options` and re-applies it to any (re)opened 1:1
and MUC tab via `ChatWidget.set_text_scale`, including while binding the
shared QML scene, so closed-and-reopened tabs keep their zoom. The Preferences slider (50–300 %) is synced bidirectionally with
the live factor. Because Chromium handles Ctrl+wheel itself once the page
owns focus (the widget's `wheelEvent` is never invoked), the WebEngine view
relays the factor through its always-running 250 ms scroll poll: it compares
`QWebEngineView.zoomFactor()` with `self._zoom`, clamps the change, ignores it
while a document is loading, and only relays values that differ from
`self._zoom` (no feedback loop) — Qt 6 dropped the `zoomFactorChanged` signal,
so property polling is the only reliable relay. The same
`zoom_changed → text_scale_changed → config.save() + snapshot`
chain runs, so wheel/pinch zoom persists. The 50–300 % slider is a
`_SnapSlider`: user drags, clicks and keys snap to the 10 % grid, while
programmatic `setValue` (zoom sync from the wheel) stays exact.

### 10.1.1 QML Inline Audio Playback

QML inline audio is owned by a root-level lazy `Loader` in
`resources/qml/chat/ChatView.qml` outside the `ListView`, loading
`InlineAudioEngine.qml` only on the first audio play.  The engine keeps the
source, play/pause/seek/volume state and the owner tab's `chatKey` plus message
ref; `InlineMedia.qml`/`InlineMediaPlayer.qml` bind the audio card controls to
that engine, while video keeps its delegate-local `MediaPlayer`.  Delegate
destruction never stops the persistent audio engine, so model replacement and
tab switches leave playback running and returning to the owner tab re-binds the
card controls.  Closing the owner tab or releasing the shared scene calls
`QmlChatView.stop_inline_audio`; `pauseMedia()` pauses the active audio when
the media viewer opens.  `ChatQmlBridge.inlineAudioStateChanged` ->
`QmlChatView.inline_audio_state_changed` reports `(owner_jid, active, playing,
url)` to `ChatWindow._tab_audio_state`/`tab_audio_state()` (keyed by the
original tab).  `_apply_tab_icon` draws the status icon and, while `playing`
is true, a `speaker.svg` badge immediately after it in the left-side
`_TabStatusIcons` tab-button widget (the only slot for two icons on QTabBar;
the text shifts right, paused/stopped hides the speaker, and an absent status
shows only the speaker); tab moves and closes keep the widget with its tab.
Width changes call `_TabBar.relayout_tab()` to force a fresh tab rect and
repaint the old+new area, preventing nick overlap and stale pixels on a
background tab.
QtMultimedia remains lazily imported (never from `ChatView.qml` or
`InlineMedia.qml`).

### 10.1.2 QML Lazy Window Materialization

A QML tab switch keeps the raw entries/payloads in `QmlChatView` and converts
rows with `_row()` only when they enter the active render window:
`replace_entries(entries, builder, marker_index)` stores raw entries plus a
builder, `_materialize_row()` caches each converted row, and window slides/jumps
materialize only newly exposed rows. `ChatWidget._render_all()` passes a lazy
builder, precomputes the unread-marker index, and calls `prepare_replace()`
rather than `view.clear()` so the shared model is reset once. Source-row
updates/receipts/media/avatars still reach the source; unmaterialized rows are
converted when needed. Sender avatar resolution is memoized per render in
`ChatWidget._icon_uri_cache` (direction, sender JID, sender nick), invalidated
on full renders and avatar/radius/visibility changes, avoiding repeated MUC
participant scans and data-URI construction. DEBUG `RENDER[replace]` reports
source rows, window size, lazy mode and replace time.

### 10.2 QTextBrowser Fallback

When QWebEngine is not available, falls back to `QTextBrowser` with plain HTML
appending. No CSS themes, but functional. The typing block is marked and removed
on clear; new messages are inserted before it (no stale "пишет…" lines).

### 10.3 Chat States (XEP-0085)

`gone` sets the window title and chat header status to
«пользователь закрыл чат» (`chat_activity_gone` i18n key); any later non-`gone`
state clears it. MUC chats ignore remote activity.Typing state is stored per
`ChatWidget` (`_typing_active`/`_typing_name`) and applied only to the active
view; the shared QML scene clears `typingText` on detach/unbind and applies
the target tab's state on attach/resume, so a typing footer cannot cross
contacts or conferences and `paused`/stop received while inactive clears it on
return. A conference private message's XEP-0085 state keeps its `room/nick`
conversation key (`_muc_pm_target`, including real-JID PMs with the MUC user
extension), while normal 1:1 states use the bare JID and `groupchat`/`error`
chat states are ignored; `MainWindow._typing_chat_name` uses the occupant nick
and updates only that PM tab/chat. Closing a chat tab
(`close_chat`) discards the stored remote activity, so reopening the tab starts
with a clean title and header. A chat-state child echoed in a `type="error"`
reply (e.g. `service-unavailable` for an offline peer) is ignored, and an
offline presence clears the stored remote activity, so the title never says
«активен» for a contact that is not online.

## 11. Chat Themes (`ui/chat_themes.py`)

### 11.1 Template System

Adium-compatible chat skins from `resources/chatskins/`.

Default skin: `minimal-mod/`

Template files:
- `Incoming/Content.html` — first message from contact
- `Incoming/NextContent.html` — consecutive message from same contact
- `Outgoing/Content.html` — first message from self
- `Outgoing/NextContent.html` — consecutive message from self
- `Status.html` — system/status messages (renders `%time%`; the QML status row
  shows the same normalized timestamp in a separate top-right `statusTime`
  element with the ordinary message time typography/muted color, and omits it
  when empty)
- `main.css` — base stylesheet
- `Variants/*.css` — 27 color variant stylesheets

### 11.2 Template Variables

| Variable | Description |
|----------|-------------|
| `%sender%` | Sender display name |
| `%message%` | Message body (HTML) |
| `%time%` | Timestamp (hh:mm:ss) |
| `%senderColor%` | Color for sender name |
| `%userIconPath%` | Path to user's buddy icon |
| `%textbackgroundcolor{0.75}%` | Background with opacity |

### 11.3 Rendering Pipeline

1. `ChatThemeFactory.render_message()` fills template variables
2. `ChatView.add_message()` wraps in JSON, calls JS `addMessage`
3. JS creates `<div>`, appends to `#chat`, scrolls to bottom
4. Auto-scroll only if user was near bottom

### 11.4 Message Styling (XEP-0393/0394)

When enabled (Preferences → Chat), `xmpp/message_styling.py` parses the plain
text body first: `*strong*`, `_em_`, `~strike~`, `` `code` ``, ```` ``` ````
(pre) and `>` (blockquote). The styling fragment hook escapes text, links URLs
and swaps emoticons for the remaining plain spans only — never inside
`<code>`/`<pre>`. Incoming messages that carry `<unstyled/>` (or the setting
being off) fall back to the plain pipeline. Supported feature is advertised as
`urn:xmpp:styling:0`.

**XEP-0394 Message Markup** is rendered by `xmpp/message_markup.py` when a
message carries a `<markup xmlns='urn:xmpp:markup:0'/>` element: the body
stays the single source of truth and the element's `<span>` (emphasis/strong/
code/deleted), `<bcode>`, `<list>`/`<li>` and `<bquote>` ranges (unicode code
points) are applied over it. The structured markup takes precedence over
XEP-0393, is parsed on receive (`client.message_markup`), stored in the
history `markup` column and threaded through the same pipeline as `media`.
Leading quote/list markers (`>`/`*`) are stripped per nesting level for
presentation; unknown elements are ignored (forward compatibility). When a
reply fallback quote prefix is removed, `rebase(markup, removed_prefix,
length)` shifts/clamps the stored ranges (keeping an empty range dict when all
ranges were in the quote) so a `bquote` cannot swallow the answer. Toggleable
with the same «Format message text» option.

**Chat font override**: `ChatThemeFactory.set_chat_font(family, size)`
(read from `appearance.chat_font` / `chat_font_size`, empty/0 = Qt default)
appends a `body { font-family: '…' !important; font-size: …pt !important }`
rule to `generate_page` / `generate_empty_page`. Message-text descendants
`.sender`, `.fromstatus`, `.next_label`, `.time_initial`, `.stanza-action` and
`.stanza-reply` force `font-family: inherit !important`, so the override
reaches message text without touching avatar/emoticon `<img>` sizing (images
scale only with `chat.text_scale`).

**Nickname font override**: `ChatThemeFactory.set_nick_font(family, size)`
(read from `appearance.nick_font` / `nick_font_size`, empty/0 = inherit the
chat font) appends a `.sender { font-family: '…' !important; font-size: …pt
!important }` rule to the page. When the chosen skin packs no
`class="sender"` on its sender element (e.g. `candy`), `render_message`
wraps the `%sender%` expansion in `<span class="sender">` so the selector
applies; skins with their own sender class (e.g. `minimal-mod`) are never
double-wrapped. The nickname font follows the chat font for its "default"
label in Preferences (a real chat font wins, otherwise the system font).

**MUC participant font**: `ChatWidget.set_participant_font(family, size)`
(from `appearance.participant_font` / `participant_font_size`) sets the font of
`ChatWidget._users_list`, which the participant row widgets and labels inherit;
`ChatWindow.set_participant_font` remembers it in `_participant_font` and
applies it to every new MUC tab (so the sidebar keeps the stored typeface
across reconnects). Re-renders the participant list (`_render_muc_users`) so
section headers pick up the family too. Ctrl+wheel changes only the size
(`_ParticipantList.wheelEvent` → `participant_font_zoom_requested`).

**Spell checking**: `ui/spellcheck.py` provides an optional `enchant`
backend (Debian `python3-enchant`, or `pip install stanza-im[spellcheck]`;
system `libenchant-2-2` + `hunspell-*` dictionaries). `SpellCheckService` loads selected dictionaries in
a worker thread, accepts a word if any dictionary knows it, and fills an LRU
cache. `SpellCheckHighlighter` applies Qt's red `SpellCheckUnderline`; URLs,
e-mail, `xmpp:`/`geo:`/`aesgcm:` links, `@nick`, `#tag` and `/commands` are
ignored. Script routing only checks words whose scripts all have an active
dictionary (no `hunspell-ru` → Cyrillic is skipped, not marked wholesale).
`_ChatInput` adds a context submenu with merged suggestions and «Добавить в
словарь» (`add_to_personal`). `MainWindow._apply_spellcheck_settings` reloads
in the background on settings apply; new and open tabs receive the shared
service via `ChatWindow.set_spellcheck`. Without the `enchant` module or dictionaries the feature is off.

**Server archive search (XEP-0431)**: the History Manager's «Искать на
сервере» toggle is enabled only when the selected contact's account domain or
the room advertises `urn:xmpp:fulltext:0`. `JabberClient._mam_fulltext_query`
adds the `{urn:xmpp:fulltext:0}fulltext` field to a MAM form and
`search_mam_fulltext` collects one page (100 rows) with a separate collector,
never touching the ordinary MAM cursors. 1:1 searches target the user's archive
with `<with>`; MUC searches target the room archive. Returned rows are parsed
by `_mam_rows(is_muc=…)`, decrypted for 1:1 OMEMO and stored with
`archived=True`, so they appear in the normal calendar/day view; «Загрузить
ещё» repeats the query with the RSM `after` cursor. The feature is optional
and server-dependent (XEP-0431 is Deferred).

**Message input font**: `ChatWidget.set_input_font(family, size)` (from
`appearance.input_font` / `input_font_size`, defaulting to the chat font) sets
the input's font; `ChatWindow.set_input_font` remembers it in `_input_font` and
applies it to new tabs. Its placeholder («Отправить») is drawn by
`_ChatInput.paintEvent` with the widget's own font (`set_placeholder`), because
Qt's built-in placeholder uses the style-resolved font, which a non-empty
application stylesheet resets to the application default. Ctrl+wheel changes
only the size
(`_ChatInput.wheelEvent` → `input_font_zoom_requested`). All three widgets use
`ui/font_zoom.py` (`FontZoomMixin`, 6–48 pt); MainWindow persists the size,
calls `ChatWindow.set_input_font`/`set_participant_font`/`_apply_roster_font`
so every open tab and every new tab picks it up, and calls
`PreferencesDialog.sync_font_size` so the dialog spin box follows.
`MainWindow.__init__` ends with `_on_settings_applied()`, so the saved fonts
(and every other setting) are active from the first frame. The apply skips
unchanged font/roster/avatar/MUC-name work; the app stylesheet is reset only
when its menu/tab/selector/tooltip signature changes. The participant nick
is drawn by `_FadeLabel.paintEvent`, which uses the label's stored
`_effective_font` on the pixmap painter (immune to the application-stylesheet
font reset) and the section headers use a bold copy of the list font, so
Ctrl+wheel scales nicks and group titles together so the nick actually resizes with the list font. A non-empty application
stylesheet (`MainWindow._apply_widget_fonts`, from the menu/tab/selector/tooltip
fonts) makes Qt re-polish the widgets without a stylesheet of their own and drop
these fonts, so `ChatWindow.reapply_fonts` runs right after
`_apply_widget_fonts` and `ChatWidget.showEvent` re-applies them on tab show
(`ChatWidget.reapply_fonts`).

**Preferences defaults**: on the «Шрифты» tab, empty/zero values display the
*real* font that would be used: the family combo's first entry is the plain
default family name and the size spin shows the real size marked with a compact
«<size> pt (*)», the full phrases («По умолчанию — <family>» / «<size> pt
(по умолчанию)») living in the two tooltips, both resolved by
`PreferencesDialog._default_app_font` from `QApplication.font()`; the stored
value stays `""`/`0`. The size spin is **left-aligned** (`setAlignment(AlignLeft)`),
and each font row's family
combo + size spin **expand with the dialog** (`ExpandingFieldsGrow` + an
`Expanding` policy and a 3:1 stretch in `_font_row`). **Ctrl+wheel** over the
**menu bar** or a **tab bar** changes `appearance.menu_font_size`/`tab_font_size`
(`MainWindow._handle_widget_font_wheel`, in the app event filter; the event is
consumed so the tabs do not switch). The «Браузер сервисов» and «Разделы
настроек» rows use the same family+size editor; their icons scale with the
effective point size, Ctrl+wheel zooms the service-browser tree and the
section navigator, and both values persist immediately.

### 11.5 Message Replies (XEP-0461)

The per-message reply trigger is an anchor
(`<a href="stanza:reply:%REPLY_TARGET%">`, placeholder filled by
`ChatView._mark_message` via `_compose_reply_target`). Clicking it never
navigates: the `_ACTION_JS` document handler preventDefaults the anchor and
stores its `href` in `window.__stanzaReplyRef`, and the always-running scroll
poll delivers that `stanza:reply:` reference to Python as a `link_clicked`
(exactly like the `window.__stanzaEditRef` edit relay) — so the chat document
is never reset by the click. Pressing `Up` in an empty input starts a reply to
the newest incoming message (`ChatWidget._reply_to_last` skips our own entries
and those without a replyable id; Ctrl+Up remains the XEP-0308 edit shortcut).
While the quote is untouched, further `Up` presses cycle to older reply targets
and `Down` cycles back to newer ones; `Down` on the newest target cancels the
reply. Typing an answer restores normal cursor movement. Pressing `Down` while
the reply is untouched (the input holds exactly the
inserted quote) cancels it.
**Control-link rule (mandatory):** every `stanza:` control link the chat
renders — message-menu buttons *and* links placed elsewhere, e.g. the
`ChatWidget.show_voice_prompt` status line — must be relayed in-page instead of
navigated: an `a[href^="stanza:…"]` branch in the `_ACTION_JS` document handler
calls `e.preventDefault()` and stores the href in a `window.__stanza<Name>Ref`
variable; the always-running scroll poll appends that variable at the **end** of
its result array (indices are positional — earlier entries are never
renumbered); `_on_scroll_position` reads it, guards the repeat with
`self._last_<name>_ref` and emits `link_clicked`; a matching
`_clear_<name>_request()` helper resets the variable, and `ChatWidget._open_link`
routes the scheme. On QML, `ChatQmlBridge.openLink` queues `linkClicked` with
`QTimer.singleShot(0)` so handlers (quick response/action, delete/edit/react)
never mutate the model while the delegate's `MouseArea.onClicked` event is
still dispatching; synchronous removal of the clicked quick-response button or
appending an outgoing row there could delete the delegate mid-event and crash
Qt Quick. Without the branch Chromium navigates, `_StanzaPage.
acceptNavigationRequest` denies the request and the resulting
`loadFinished(false)` makes `_probe_chat_alive` reload the page, so the whole
conversation disappears. `tests/test_ui_tweaks.py` checks this statically (every
`window.__stanza*Ref` set in `_ACTION_JS` must be polled and have a
`_clear_*_request` helper).
Real links request a navigation intercepted on the C++ side by
`_StanzaPage.acceptNavigationRequest` → `ChatView._accept_navigation`, which
emits `link_clicked` for the `stanza`/`mam`/`http`/`https`/`mailto` schemes
and denies the in-view load. The "local history was cleared — load it from
server" marker is a `stanza:load:` control link (`a.stanza-load`, the same
`preventDefault` + scroll-poll relay as reply/edit/mention), so it reloads the
server history without relying on a `mam:` navigation. `stanza`/`mam` are
pre-registered as app-handled
schemes (`QWebEngineUrlScheme.registerScheme`) with the `Path` syntax, which
preserves the opaque `stanza:view:…`/`xmpp:…` forms verbatim (so `linkUrl()`
still reports them to the media context menu). Chromium thus never starts a
real load or error page; a stray `loadFinished(false)` from a blocked link is
self-healed by `_on_load_finished`/`_probe_chat_alive` (which probes that
`#chat` survived and un-wedges the pending buffer; a truly lost document
reloads the empty page and emits `document_lost`, so
`ChatWidget._restore_after_document_lost` re-renders the whole window), and
`refresh_avatars`
updates avatar `<img>` elements in place rather than reloading the document.
No QWebChannel call, console mirror or WebChannel-dependent JS is involved for
control clicks, so they reach Python even when the WebChannel transport is
unavailable. `ChatWidget._handle_reply_uri` decodes the URI and
inserts the referenced message into the input as an XEP-0421 quote block
(`> Sender wrote:\n> text`) with the cursor below it; a reply banner
(`chat_widget._reply_ctx`) stays as an indicator and `×` cancels, removing the
inserted quote. The `qwebchannel.js` glue prefers Qt's `:/qtwebchannel`
resource and falls back to the packaged `resources/qwebchannel.js`.
`JabberClient._attach_reply` attaches a `<reply xmlns='urn:xmpp:reply:0'
to='…' id='…'/>` as the **first child** of the `<message>` stanza; since the
quote is already in the body no automatic XEP-0421 fallback is prepended.

- Replyable ids: 1:1 messages use the local `origin-id` when present, else the
  message `id`; MUC messages use the server-assigned `stanza-id` (by the room's
  bare JID). Rendering falls back through `origin_id` → `archive_id` →
  `message_id` → `stanza_id` (`ChatWidget._reply_target_id`), and a QML row
  `ref` also falls back to `stanzaId`, so a server-only id is still tracked as
  visible/unread; the action is never a silent no-op.
- When no reference id can be resolved the reply is still composed: the quote
  goes into the input and the message goes out as a plain `chat`/`groupchat`
  body (no `<reply/>` element). `_send` attaches the reply reference only while
  the quote is still in the body.
- Received replies are stored in history (`origin_id`, `reply_to`, `reply_id`
  columns) and rendered with the referenced text in a `.stanza-reply` quote bar
  above the body; leading XEP-0421 quote lines are stripped from the displayed
  body and the stored XEP-0394 markup is rebased over the remaining text, so a
  quote `bquote` range cannot wrap the answer. Supported feature advertised as
  `urn:xmpp:reply:0`.
- The quote bar is clickable when the referenced message resolves to a local
  DOM id: `render_reply(sender, snippet, target_id)` wraps it in a
  `stanza:jump:<urlencoded id>` anchor. The `_ACTION_JS` click handler
  preventDefaults it (never a navigation) and scrolls the matching
  `.stanza-message[data-stanza-id]` node into view with a brief
  `.stanza-jump-highlight` flash; if the row is only in Python `_history` but
  its DOM node was trimmed, `_ensure_entry_rendered` prepends the missing slice;
  if it is not loaded yet it relays the reference through
  `window.__stanzaJumpRef` (scroll poll → `link_clicked` →
  `ChatWidget._jump_to_message`). The jump then walks the **local** SQLite
  archive only (`history.message_exists` + `older_available_timestamp`/
  `load_older_timestamp`, bounded by `_JUMP_MAX_PAGES`) — the server is never
  contacted — renders the loaded pages and scrolls. Those pages are prepended
  with `keep_position=False` so the reading-anchor restore (`restoreAnchor`)
  cannot revert the jump, and the target node is matched by `data-reply-id` or
  `data-stanza-id`. `ChatWidget._reply_reference` returns
  `(sender, snippet, target_id)`, where *target_id* is `_reply_target_id`
  (`origin_id` → `archive_id` → `message_id` → `stanza_id`).

### 11.6 MUC Mentions & Nick Completion

- In groupchats the incoming sender name is rendered as a clickable
  `stanza:mention:nick` link (`ChatThemeFactory.render_message(mention=...)`,
  enabled per view via `ChatView.mention_senders`). Clicking it inserts
  `nick: ` at the cursor and focuses the input
  (`ChatWidget._handle_mention_uri`); the action is ignored in 1:1 chats. Like
  reply/edit the mention is a plain anchor whose click is preventDefaulted by
   the `_ACTION_JS` document handler and relayed through
   `window.__stanzaMentionRef` by the always-running scroll poll (never a
   navigation), so a nick click can never reset the chat document. The mention
   link (and the message action buttons `action-react`/`action-reply`/
   `action-delete`) reset the skin's dashed `a` underline in their resting
   state; the mention keeps its styling on hover.
- `Tab` / `Shift+Tab` in a MUC input completes the nick before the cursor and
  cycles the candidate list with wrap-around on repeat presses. A nick that is
  the first token of the line is inserted as an address (`nick: ` with a
  trailing space); a nick completed mid-line is inserted bare. The previously
  inserted token is tracked and replaced, so the cycle never accumulates text,
  and any edit restarts the search (`ChatWidget._tab_complete_nick`).

### 11.7 Room Management (XEP-0045)

The MUC tab header shows a gear button after the bookmark (hidden on 1:1 tabs),
enabled only for owners/admins (`MainWindow._apply_muc_admin`, fed by our
affiliation in `_muc_users`). It opens a non-modal `MucConfigDialog`
(`ui/muc_config_dialog.py`) with four tabs (the hats, settings and management
pages scroll, so the dialog can be shrunk below its content; it opens taller,
≈720 px bounded by the screen, and its width is fitted to the widest page so a
normal form shows no horizontal scrollbar):

- «Участники» — a `QTreeWidget` with the four affiliation groups (Владельцы =
  owner, Администраторы = admin, Зарегистрированные пользователи = member,
  Заблокированные = outcast), columns «Jabber ID» and «Примечание» (the
  XEP-0045 `<reason>`), a live filter over JID/note/category (NFKC + case-fold,
  native clear button, matched/total group counts, empty categories hidden),
  and Add/Edit/Delete buttons (Edit/Delete enabled only
  with a selected participant). Add/Edit use `_ParticipantEditDialog`
  (category + JID + note); Delete confirms and sets affiliation `none`.
  `client.muc_get_affiliations` builds a custom `muc#admin` IQ so the `reason`
  survives (slixmpp's `get_affiliation_list` returns only JIDs); a failing
  category is left empty.
- «Шапки» — XEP-0317 hats, see §11.7.1 (always shown; owner/admin only).
- «Настройки» — enabled for the owner only; fetches the `muc#owner` room form
  (`client.muc_get_config`) into a `DataFormWidget`, whose `list-single`
  selectors are all sized to the widest one (`_align_selectors`); a `text-multi`
  field is a multi-line `QPlainTextEdit` whose value is the list of lines, and a
  `jid-multi` field (the captcha whitelist) one normalised JID per line.
- «Управление» — enabled for the owner only («Удалить конференцию», after a
  confirmation, with an optional «Причина» → `client.destroy_room` →
  `xep_0045.destroy`, XEP-0045 §10.9). The dialog emits `room_destroyed(room)` on
  success (the MainWindow closes the tab and drops the room from every per-room
  map; the bookmark stays) and shows the error inline otherwise.

Edits are collected and applied on «Ок» (`client.muc_set_affiliation`,
`client.muc_set_config`); «Отмена» discards them. Only what changed is sent:
affiliations when the participant list was edited (each pre-validated against
the XEP-0045 rule — owners may modify any list, admins only member/outcast, and
the edit dialog warns immediately otherwise) and the configuration only when a
form value changed, as a fresh `type='submit'` form built by
`client.muc_set_config(room, values)` (the server's own form is never mutated).

A room destroyed by its owner notifies the occupants with an unavailable
presence carrying `<x xmlns='http://jabber.org/protocol/muc#user'><destroy
jid='alternate'><reason>…</reason></destroy></x>` (§10.9).
`core.client._muc_destroy_info` parses it, and `_on_groupchat_presence` handles
it once per room (before the ordinary occupant path, so no "left" lines are
produced): it drops the cached `GroupChatInfo` and `_known_rooms` entry, ends
the room's board sessions (`WhiteboardManager.drop_room`) and emits
`muc_destroyed(room, reason, alternate)`. The UI keeps the tab open and appends
a status line with the reason, plus an OSD; a room destroyed from our own
management dialog closes the tab instead and must not retry its auto-join.

**Voice requests (XEP-0045 §7.13).** A `visitor` in a moderated room can ask for
voice with the «Попросить голос» button on the action panel above the input
(`ChatWidget.set_voice_request`,
icon `voice-request.svg`; visible/enabled only when we are a visitor and the room
advertises `muc_membersonly`/`muc_moderated`, `MainWindow._apply_voice_request`).
It sends a bodyless `<message>` (**no `type`**) with a `muc#request` data form
(`FORM_TYPE` + `muc#role=participant`); `from` is never set
(`JabberClient.request_voice`). Incoming requests are matched by a dedicated
`MatchXPath` on `message/{jabber:x:data}x` (a legacy `<x muc#user><item
affiliation='member'/></x>` from an occupant JID, with no `jid` on the item, is
also accepted; an affiliation-change notification is not). A form relayed from
the bare room is resolved from `muc#jid`/`muc#roomnick`, so the Events row
names the requester and the grant targets the right occupant. Moderators
(`_can_moderate_room`)
see the request as an Events row (`_VoiceRequestRow`: «Пользователь … просит
право голоса») with «Предоставить» (`client.grant_voice(room, nick, jid)` →
`muc#admin` `<item role='participant'/>`, XEP-0045 §8.3) / «Отклонить» (marks the
row only), plus an OSD and a tray balloon; clicking that OSD selects the
roster's Events tab via `_show_events_tab()` (raising the main window/roster
page if needed), while the rejected-request OSD keeps opening the room chat.
A rejected request (the server
throttles repeats with `<error type='wait'><resource-constraint/>`) is tracked
by the sent `id` (`JabberClient._voice_requests`) and surfaced via
`voice_request_failed` as a tray balloon + OSD (if enabled) + chat status line.
A **message rejected for lack of voice** (`<message type='error'><error
type='auth'><forbidden/>`, matched bodylessly in `_on_muc_message_error_stanza`)
emits `muc_send_forbidden`; the chat then shows a one-line prompt
(`ChatWidget.show_voice_prompt`, ≤1 per 10 s) with an
`<a href="stanza:voice">` link that fires the same `voice_requested` as the
button.

Room subject changes use XEP-0045 §8.2: `JabberClient.set_muc_subject`
addresses the bare room JID with `type="groupchat"` and the default plus
`xml:lang` subject variants; it does not change local subject state until the
server confirms the broadcast. Incoming subject-only messages (an empty
`<subject/>` means cleared) update `_muc_subjects`/`gi.subject` and emit
`muc_subject_changed(room, subjects, actor, changed)`. The actor is the `from`
resource or an occupant-id match; a real change after the join grace adds a
chat status line «Пользователь {nick} изменил тему на «{subject}»» (or
«очистил тему» / a generic variant when unknown). Rejected subject changes
surface `muc_subject_failed` as «Не удалось изменить тему…» instead of the
no-voice prompt.

The MUC toolbar's vCard button opens the room's own vCard
(`MainWindow._show_muc_room_info` → `_show_profile(room)`). `VCardInfoDialog`
shows an Edit button for room cards, enabled for owners/admins
(`MainWindow._can_edit_room_vcard`); the editor reuses `VCardEditDialog`
(`title_key="vcard_edit_room_title"`) and saves through
`client.set_room_vcard` (`xep_0054.publish_vcard(..., jid=room)`); the open
viewer is refreshed afterwards. A room without a stored vCard returns
`item-not-found` even when its disco advertises `vcard-temp`; `vcard_error`
carries the XMPP condition and a pending conference request that the user may
edit opens an empty room card so the owner/admin can create it via Edit. The
room vCard viewer, editor and confirmation boxes are parented to the chat
window (`MainWindow._chat_dialog_parent`), not the roster.

Conference display names follow `chat.muc_name_source`: `from_name` (default)
resolves bookmark name → room/disco name → JID localpart; `from_vcard`
resolves bookmark name → vCard `fn` → vCard `nickname` → room/disco name → JID
localpart. A bookmark name equal to the room JID (slixmpp's default when no
name is set) is ignored, and `client.save_bookmark` omits that name element.
`MainWindow._muc_display_name` resolves the name and
`_apply_muc_name` updates the tab title and roster row; the setting and
bookmark changes apply live (the Preferences combo has an info icon with this
order). `core/muc_info.py` caches the disco name for 2 days and the feature set
for 1 day, so a normal join does not query `disco#info` on every start.

### 11.7.1 Hats (XEP-0317, `include/hats.py` + `ui/hats_dialog.py`)

Extended MUC roles. A room that supports hats advertises `urn:xmpp:hats:0`;
occupants' hats arrive as a `<hats xmlns='urn:xmpp:hats:0'/>` list of
`<hat uri title hue xml:lang/>` right under the presence. `JabberClient.\
_on_groupchat_presence` parses it with `hats.parse_hats` into
`gi.users[nick]["hats"]` and forwards it with the `groupchat_presence` event;
`MainWindow._muc_users[room][nick]["hats"]` feeds the participant tooltip
(«Шапки» line, coloured) and `ChatWidget._user_hats` (message chips).

- **Management** (`HatsTab`, embedded in `MucConfigDialog`, owner/admin, always
  visible; a room without `urn:xmpp:hats:0` shows `hats_unsupported` with the
  buttons disabled) lists configured hats from the `list` command as top-level
  categories and the assigned users from `list-assigned` underneath (falling
  back to the presence hats when the command returns nothing). Buttons:
  Создать/Изменить/Назначить/Снять/Удалить — Изменить/Удалить require a
  selected category, Снять a selected user, Назначить at least one hat.
- **Colour**: `HatEditDialog` has a required «Название» and an optional colour;
  a picked `QColor` is stored as the `hats#hue` angle and rendered through the
  XEP-0392 HSLuv conversion (`hue_to_color`, validated against the XEP test
  vectors) when the chip is drawn.
- **Commands**: `client.hats_create/update/destroy/assign/unassign/list/
  list_assigned` build custom `<command/>` IQs on the
  `urn:xmpp:hats:commands` nodes (execute → submit); `room_supports_hats` is a
  cached disco#info probe. The create URI is
  `urn:xmpp:hats:<sha1(room + "\x00" + title)>`.
  The form is submitted with `action` taken from the server's `<actions/>`
  (`complete` if absent, which ejabberd requires), and the URI goes into the
  field var the returned form declares (`hats#uri` for `create`, `hat` for
  `destroy`/`assign`/`unassign` on ejabberd); an error `<note/>` raises so the
  tab shows it instead of a silent reload.
- **Context menu**: the participant context menu gains a «Шапка» submenu after
  «Изменить роль» (owner/admin only) with «Назначить» (`HatAssignDialog`, the
  user preselected; present users or a manual JID) and «Снять»
  (`HatUnassignDialog` lists the user's hats, then confirms).
- **Rendering**: messages show the sender's hats as coloured `.stanza-hat`
  chips right of the nick (`ChatThemeFactory.render_message(hats=…)`; the
  QTextBrowser fallback appends them as `[Title, …]` text).

### 11.8 MUC Join Reliability

- Presence status lines (`muc_user_joined`/`muc_user_left`/`muc_status_changed`)
  are rendered only after a successful join: `MainWindow` tracks `_muc_joined`
  (set in `_on_muc_joined`) and a 2 s `_muc_join_grace`, so the server's initial
  occupant dump is never shown as "X joined" even when history loading lags.
- **Kick/ban statuses**: `client._muc_moderation_info` reads the `muc#user`
  status/item of MUC presences and join errors (`307`/role `none` → kicked;
  `301`/`outcast` → banned; reason/actor extracted). A moderation dict is
  appended to `groupchat_presence` only when present. A self kick/ban adds
  `muc_self_kicked`/`muc_self_banned` with the current time to the open room
  tab (or tray/OSD when none), marks `GroupChatInfo.joined = False`, clears the
  active room UI while keeping the tab as history (`close_chat=False`), and
  stops auto-join retries; another occupant gets `muc_user_kicked`/
  `muc_user_banned` with the reason instead of the generic left line (gated by
  `chat.muc_show_presence`). A banned join rejection emits deduped
  `muc_join_banned(room, reason, actor)` instead of `muc_join_error`; a manual
  join keeps its tab with the `muc_self_banned` status, an auto-join closes the
  tab and shows the same text via tray/OSD. Ordinary forbidden/members-only
  join errors keep the existing `_abort_muc_join` path. Status lines carry the
  local timestamp from `ts_to_time`; the QML status row renders it in a separate
  right/top `statusTime` with the ordinary message timestamp font/size/muted
  color, while the body wraps left (empty history-load markers remain
  timestampless), matching the WebEngine `Status.html` and QTextBrowser status
  rendering. Status lines carry sortable add-time metadata parallel to the
  `_status_lines` tuples; `ChatWidget._render_stream` interleaves them
  chronologically with `_ordered_entries()` for QML (lazy status marker entries
  in `replace_entries`/snapshots) and for WebEngine/fallback, preserving their
  positions across a resume or re-render.
- A MUC join error presence is caught by a dedicated `MatchXPath` handler
  (`client._on_muc_join_error_stanza`) because `join_muc_wait` does not reliably
  raise for it and slixmpp routes it to `muc::<room>::presence-error` rather than
  `groupchat_presence`; it emits `muc_join_error` with the condition.
- A permanent rejection — `muc_join_error` with
  `forbidden`/`registration-required`/`not-allowed`/`banned` — aborts the
  optimistic join (`MainWindow._abort_muc_join`, which also cancels the pending
  join task): the pseudo-occupant is dropped, the room is removed from the
  conference roster and its tab closed, and the reason is shown (message box for
  a manual join, tray balloon/OSD for an auto-join). A members-only room cannot
  be entered until we are added.
- Auto-joined rooms are retried after transient `muc_join_error` conditions
  (`timeout`, `unknown`, `remote-server-timeout`, `internal-server-error`,
  `service-unavailable`) with a bounded 5/15/45 s backoff
  (`MainWindow._schedule_autojoin_retry`/`_retry_muc_join`); other permanent
  conditions surface a failure status. The auto-join history load is
  `background=True`: it prepares the window/separator but does not reconcile or
  mark the persisted unread counter until the user opens the tab. An unread
  conversation without a read/seen anchor uses a truthy empty sentinel, so its
  whole loaded suffix is unread.
- `JabberClient._on_session_start` sends the initial presence **first**, then
  requests the roster and fetches the bookmark list / joins auto-join rooms in
  the background (a room removed on another client is never joined); a
  successful empty answer is not an error, and only a failed fetch is retried
  (1/2 s) in the background. On a **new session** (never an XEP-0198
  `session_resumed`) it first resets stream-bound MUC state
  (`_reset_muc_session_state`): snapshots every previously joined room and any
  queued outgoing-message target with its nick/password, clears `joined`,
  `users`, `pending_history`, ping activity/join tasks and the xep_0045
  room/nicks registry, and emits `muc_session_reset`; after the initial
  presence `_restore_previous_muc_rooms` immediately rejoins **all**
  previously joined rooms (also non-bookmark/manual rooms), while bookmark
  auto-join only adds newly bookmarked rooms and skips a join already in
  flight. `MainWindow._on_muc_session_reset` clears stale `_muc_users`,
  `_muc_joined`, grace/retry/moderator state and every open room's sidebar;
  `join_muc` clears the client occupant map and `_on_muc_joined` replaces the
  UI occupant membership with the fresh dump instead of keeping ghosts, but
  merges rich state for nicks still present: `_emit_muc_joined` passes
  structured occupant dicts from `gi.users`, and `_on_muc_joined` combines
  live role/affiliation/real_jid/caps/client fields with the previous entry
  and cached avatar (`_muc_cached_avatar`, including `room/nick` and real-JID
  disk fallback), so pre-self-presence occupants keep their moderator grouping,
  real JIDs and avatars while absent participants are dropped. Stream resume
  keeps memberships unchanged. The fetched list is handed to the Bookmarks tab
  once (`bookmarks_snapshot()`). PEP subscriptions are gated by the contact's
  advertised caps and paced by a semaphore, so RSS/transport peers do not get a
  five-node IQ burst. `_autojoin_bookmarks` skips only rooms that actually
  joined or have a join in flight (`GroupChatInfo.joined` plus
  `muc_join_active`), so a stale entry from a failed attempt does not block the
  retry; `client.join_muc` cancels a pending join task before starting a new
  one. `client.leave_muc` catches slixmpp's missing-room
  `KeyError`, optionally sends a directed unavailable presence and always clears
  the local room state. A new MUC tab defers its local history until
  `muc_joined` and appends the buffered history in one DOM turn, avoiding a
  first-render race on the WebEngine page.
- **MUC outgoing guard**: `client.send_muc_message` queues instead of sending
  when the room is not joined or the transport is offline (a groupchat row is
  rendered only from the server echo). The bounded 50-message outbox stores
  body/reply/edit/media/lang fields, triggers a rejoin with the saved
  nick/password, and flushes in order from `_emit_muc_joined`; queued
  messages survive transient retries and reconnect. Terminal join failure,
  leave or room destroy drops the outbox and emits
  `muc_send_failed(room, condition, count)`, which `MainWindow` shows as a
  timestamped status line. [`tests/test_muc_reconnect.py`]
- `MainWindow._classify_bookmarked_conferences` (run after bookmarks load and on
  roster additions) moves a bookmarked room that is also a plain roster contact
  into the conferences group only when the room is actually joined or its
  bookmark asks for auto-join; a plain (non-autojoin, unjoined) bookmark is not
  forced into the Conferences group and stays in its own contact group.
- **XEP-0410 self-ping**: `JabberClient._muc_self_ping_loop` (started on
  `session_start`/`session_resumed`, stopped on disconnect) checks joined rooms
  every minute; after 15 minutes without inbound traffic (`_mark_muc_activity`
  is called from groupchat presence/messages/subjects) it sends
  `<iq type='get' to='room/nick'><ping xmlns='urn:xmpp:ping'/></iq>` with a 30 s
  timeout. `service-unavailable`, `feature-not-implemented`, `item-not-found`,
  `remote-server-not-found`, `remote-server-timeout` and timeouts keep the room;
  any other error triggers `join_muc` (rejoin). A room mid-rejoin
  (`GroupChatInfo.joined` false, e.g. a `/nick` change) is skipped.

## 12. Tray (`ui/tray.py`)

- System tray icon (built from `resources/images/scalable/apps/stanza-im.svg` +
  PNGs via `build_app_icon()`, multi-size 16/22/32/48)
- Context menu: Show/Hide, Quit
- Click: toggle main window visibility
- Middle-click: `cycle_unread_requested` → MainWindow opens the topmost roster
  contact with a **notification** unread (1:1/PM unread; conferences by
  `notifications.tray_conference`) and marks it read, so each subsequent
  middle-click advances to the next one until none remain
  (`MainWindow._on_tray_cycle_unread`)
- The tooltip (`TrayIcon.set_tooltip`, `MainWindow._update_tray_tooltip`) is
  `APP_NAME` before login; after login it adds «Активный аккаунт: <jid>» and the
  Digest-style unread summary (`MainWindow._unread_stats`: contact messages,
  conference mentions, Events), only for non-zero lines. It is refreshed by
  `_recount_unread` and by the fast per-message `_bump_unread` path, so a live
  message burst cannot leave the tooltip at an older count than the OSD/badge.
- Blinking: a smooth 1 s fade when notification unread messages exist (same
  policy as middle-click; ordinary conference messages still show a badge but
  do not blink under the default `mention`). Conference keys use
  `_conference_chat_keys`; its inputs are built once per recount and the set
  is passed into every `_notification_unread_count` call (O(N), not a rebuild
  per chat), and `_reset_unread` relies on the single
  `_store_read_state`→`_recount_unread` pass. A non-conference unread key with
  no visible roster row is excluded from `_notification_unread_total` (the
  counter is kept), so an old one-off chat or removed contact cannot blink
  forever. It is active **only
  while logged in** (`MainWindow._sync_tray_blink`, driven by the derived
  `_recount_unread` total, started on `session_started`/`stream_resumed` and on
  new unread, stopped on `disconnected`/`sm_failed` and whenever the total
  reaches zero), so restored counters do not blink on the login screen.
- Unread counters are persisted (`$XDG_DATA_HOME/stanza-im/<jid>/unread.json`,
  `core/unread_state.py`) and restored on startup: the roster badges come back
  exactly as before the restart (`MainWindow._unread_chats` is the single
  record store; `_unread_counts`/`_unread_mentions`/`_unread_displayed` are
  derived views, applied in `_add_roster_item`/`_sync_conference_roster`,
  saved with a 1 s debounce and on quit). A restored unread of a **not
  running** bookmarked conference is cleared once the bookmark list is known
  (the read/seen anchor is preserved); pending auto-join rooms survive until a
  failed join, and leaving a room clears its count (`_clear_inactive_conference_unread`).
- The same counter drives a Psi-style indicator on the chat tabs and the window
  title (`_push_unread_to_chat` → `ChatWindow.set_unread`): `[N] name`, painted
  `#cc0000` for a 1:1/private chat with unread (a conference only when a message
  mentions us), while the title reads `[<sum over the open tabs>] <active chat
  name>` (through `window_title_changed` in `unified` mode). Toggled by
  `appearance.show_unread_in_tabs` (default on).
- Every conversation kind counts unread: 1:1 (`_on_message_received`), a
  conference (`_on_groupchat_message`, with `mention=True` when the body names
  our nickname per `mentions_nick`) and a MUC private message
  (`_on_muc_private_message`, stored under the sender's chat key). A message
  arriving while its own conversation is the active one is not counted, and an
  archived MAM replay never is. `_reset_unread` also stores the read anchor
  (`ChatWidget.read_anchor()`: newest displayed message — server `stanza-id` →
  `origin-id` → own message id — plus its raw timestamp), so an unread
  conversation can be restored from the point the user stopped reading; an
  explicit «Отметить прочитанным» for a closed chat (`whole=True`) stores a
  fresh UTC boundary so a later MAM pass cannot resurrect the old block. A
  stored 1:1 MAM `sender` is a bare JID while a live row uses the roster name;
  `ChatWidget._display_sender` normalizes only the rendered name (MUC nicks are
  left untouched), including reply quotes.
  The conversation can be restored from the point the user stopped reading. The
  restore finds the row by a stable id, else by its timestamp
  (`ChatView.scroll_to_time`, for legacy rows without ids), else pages the
  archive; an unreachable anchor opens at the first unread message
  (`ChatWidget._first_unread_entry`) instead of the newest one, so the block is
  not marked read by the transient bottom position. While the anchor is
  pending, buffered chunks do not auto-scroll to the bottom, and a failed
  anchor scroll (`anchor_scroll_failed`) falls back to the first unread; after a
  fallback the view anchor lock is cancelled and scroll reports resume, a
  near-top page that arrived meanwhile is retried once the anchor settles, and
  the bottom report is ignored until `anchor_restore_pending()` clears. The anchor
  request is retained until the view confirms the target visible, so a slow
  first render cannot lose the parked scroll; a timestamp-only anchor pages
  the local archive back before a fallback. Unread reconciliation never runs
  before the initial history window exists, and a render keeps at most one
  unread divider. Once an automatic anchor restore's visible reconciliation
  leaves no unread, the tab snaps to the real bottom (`_anchor_bottom_snap`),
  so the floating bottom button disappears without a manual nudge; a restored
  anchor with remaining unread does not snap.
- Chat timestamps are formatted by `include/utils.ts_to_time`: a row from the
  current local day shows only `hh:mm:ss`, any other local day carries the full
  `YYYY-MM-DD hh:mm:ss` date. The QML timestamp box still reserves the full
  date+time width (`timeReserveWidth` from a hidden widest-digit probe) and
  right-aligns the text, keeping action buttons aligned across day boundaries.
  An open tab re-renders once on its next show after
  midnight (`ChatWidget._rendered_day`), and the prepared-HTML cache hash
  includes `local_today()` so yesterday's fragments are not reused.
- In a conference an unread message naming our nickname also shows a floating
  `@ N` button left of the `▼ N` one (shared `#stanza-fabs` row; the WebEngine
  backend uses the in-page `#stanza-mention` div, the fallback a `QToolButton`,
  click relayed as `window.__stanzaMentionPress` → `mention_jump_requested`).
  The number is the roster's mention counter (`MainWindow._push_unread_to_chat`
  → `ChatWidget.set_mention_count` → `ChatView.set_mention_count`) and ticks
  down as mentions are scrolled into view (`MainWindow._on_chat_last_seen`
  subtracts `ChatWidget.count_mentions_since`); the local `_mention_refs` is only
  the first-click target, refreshed by `_drop_seen_mentions`. Each click jumps to
  the next not-yet-shown mention (paging the local archive when it is outside the
  rendered window); the ref stays at the front until the view confirms it is
  visible, then `_confirm_mention_visible` removes it and forces the seen/mention
  update even on a bottom report. A failed jump remains retryable instead of
  becoming a no-op. The target list is
  rebuilt from the window on open (`ChatWidget.refresh_unread_mentions`) and
  after a deferred archive resolve, and a joined room loads its history with the
  read anchor (`MainWindow._on_muc_joined`), so the button appears on open and
  survives a restart.
- A conversation is marked read **only** when the user reaches the newest
  message in the view they are looking at (`ChatView.bottom_reached` →
  `MainWindow._on_chat_reached_bottom`); a background tab scrolling to its end
  never clears its counters. Opening it, switching to it, sending a message
  into it and a remote XEP-0490 state do not clear them either. The explicit
  «Отметить прочитанным» (contact context menu) and «Отметить все прочитанным»
  (Actions menu) share `MainWindow._mark_chat_read`, which clears the counters,
  the divider and publishes the XEP-0490 state.
- An incoming message is published as XEP-0490 displayed only when the view is
  at the bottom (`MainWindow._chat_at_bottom` → `ChatWidget.at_bottom`), so a
  message that lands while the user reads further up is not advertised as seen.
- Opening an unread conversation resumes it there: the anchor is resolved
  before the tab is opened (`MainWindow._restore_anchor_for` →
  `ChatWidget.set_restore_anchor`) and `set_history` scrolls to that message
  after the history window is rendered (falling back to the anchor timestamp
  and then to paging the local archive). A resumed unread tab clears stale
  `_anchor_bottom`/`_bottom_user_requested` flags from a previous bottom
  position, and a pending restore anchor takes priority over the bottom branch.
  The parked scroll is suspended
  meanwhile (`ChatView._scroll_suspended`), so the still-loading document cannot
  report the bottom and mark the fresh window read on its own. The suspension
  is held until the anchor node is actually visible (`ChatView._anchor_scroll`
  + `anchor_scroll_guard_open`, or a 2 s deadline): the first poll after the
  scroll JavaScript ran can still report the pre-scroll bottom, which marked
  the newest unread rows seen on open. `_apply_visible_unread` retries while the
  view is suspended, and a missing anchor id falls back to its timestamp
  (`ChatView.scroll_to_message(..., timestamp=...)`) instead of staying at the
  bottom. The view emits `anchor_visible`/`viewport_settled` only when the
  target is actually in the viewport; `ChatWidget.anchor_settled` and
  `MainWindow` react to that event (no fixed delay), so a short chat already at
  the bottom clears its counter/digest without a scroll. The restore scroll
  uses `highlight=False`; once it is placed,
  `ChatWidget._flash_first_unread` flashes only the unread divider in place
  (`ChatView.flash_unread_separator`), so the following message and its links
  are never covered by the animation. A conversation with no unread messages
  opens at its newest message as before.
- An unread conversation opens with **every** new message already on screen: the
  window is the ordinary tail of the conversation (`history.load_history`), there
  is no forward pager, and older messages are reached by scrolling up or the
  archive/jump menus (the jump button returns to the newest one). The persisted
  anchor therefore only does two things: it places the separator and it is the
  position the window opens at (`MainWindow._focus_chat` hands it to
  `ChatWidget.set_history(…, anchor=…)` and `set_restore_anchor` without
  touching the counters; an already rendered tab is not reloaded on focus).
- The separator is part of the message stream: `ChatThemeFactory.render_message(
  unread_marker=True)` prepends `<div class="stanza-unread">` and `_UNREAD_CSS`
  styles it `font-size: 0.85em`, so it stays one step below the chat text and
  follows the chat font and the Ctrl+wheel zoom (no skin change needed, works in
  the `QTextBrowser` fallback too). In QML it is an in-row overlay on the
  non-status separator (`unreadDivider`): the marked line is 2 px and the
  centered `unreadLabel` text is bold, both using the theme-derived saturated
  `root.unreadColor` (`#1d4ed8` on a light chat background, `#60a5fa` on a dark
  one; palette changes update it live from the actual background), a
  background-coloured mask breaks the line behind the label, and the first-row
  label is clamped into the viewport — not a `statusRow`, no background tint and
  no added delegate height.
  `QmlChatView.divider_passed` comes through `ChatQmlBridge.dividerPassed` only
  on user scrolling when the marker is fully above the viewport (programmatic,
  anchor and pinned scrolls are ignored). `ChatWidget._take_unread_marker` emits it once
  per rendering above the first message past `_unread_boundary` (matched by
  reference, else by order of arrival); a read point older than the loaded
  window (an unread block larger than `chat.history_limit`) is paged back first
  and the separator is placed afterwards, `_finish_unread_resolve` re-rendering
  the completed window and re-running `refresh_unread_mentions` so the `@` button
  survives the paging. A conversation with **no stored read point** (never read
  to its end) is wholly unread: the block spans the whole loaded window and the
  tab opens at its first message. an unread message in an open but unfocused tab is armed by
  `MainWindow._arm_unread_separator` before `add_message` renders it
  (`ChatWidget.note_unread_arrival`); an active on-screen chat is not armed, so
  arriving messages do not accumulate dividers beside one left by `mark_read`.
  The counter, the unread boundary and the rendered marker (`_divider_visible`)
  are decoupled: visible messages may become read (`_apply_visible_unread`),
  while reaching the bottom or explicitly marking the chat read (`mark_read`)
  clears the boundary/counters/mentions/MDS but leaves an already-rendered
  marker in place; a real re-render (`_render_all`, tab rebuild) resets it and
  cannot resurrect a cleared boundary. At most one rendered marker exists: QML
  `add_message(unread_marker=True)` clears the old marker, QML move/clear
  update both model and cached source rows (snapshot restore strips stale
  flags first), and WebEngine/fallback remove the old divider before adding
  the new one. The visual
  marker is removed when the user scrolls it past the top (`divider_passed` →
  `ChatWidget.dismiss_divider`, which removes only the visual marker also after
  `mark_read` dropped the boundary, keeping a still-existing boundary/counter)
  or when the view is rebuilt. When visible reconciliation advances the
  boundary, `mark_visible_unread` moves the rendered divider to the first
  remaining unread entry.
  `ChatWidget.mark_read` also clears the `@` mentions. The same pass seeds the
  jump button with the block already on screen (`ChatView.seed_unseen`); the
  count is cleared only when `ChatView._note_bottom` actually reaches the newest
  message (edge-triggered and suspension-aware), so the transient bottom during
  an anchor restore cannot wipe it. An automatic anchor restore also holds
  `ChatView._bottom_locked`; its first bottom position is ignored until the user
  scrolls away and back or explicitly marks the chat read, so a short unread
  block cannot lose its divider as soon as the restore starts. A tab hidden
  during the first restore replays it in `ChatWidget.showEvent`: if the unread
  boundary still exists, the consumed `_restore_anchor` is rebuilt from it (or
  from the first unread row), the scroll is queued after the page is visible and
  the watchdog is armed, so a first open cannot stay at the bottom. A live row
  and its later MAM copy share `origin_id`, which `ChatWidget._entry_key` checks
  before the server stanza/archive ids, so they render once.
  A hidden tab (opened with `focus=False` by an incoming message) loads
  its archive when it is first shown. The file is a **v2 payload**
  `{"account": "<jid>", "chats": {"<chat-key>": {"unread": N, "mentions": M,
  "read_sid": "<sid>", "read_ts": "<ts>", "read_ref": "<message-id>",
  "seen_sid": "<sid>", "seen_ts": "<ts>", "seen_ref": "<message-id>",
  "seen_at": <unix>}}}`,
  where *chat-key* is the conversation key the chat tabs use (bare JID for 1:1
  and MUC PM, bare room JID for a conference); the v1
  `{"count": N, "displayed": "<sid>"}` and v0 `{"jid": N}` layouts are still
  read (`unread_state.load_chats()`/`save_chats()` are the v2 API,
  `load_state()`/`save()` the derived legacy views). `read_sid` is the last
  XEP-0490
  point we published, seeded into the client on login, so the startup MDS
  catch-up does not clear unread that arrived after it; `read_ref`/`read_ts` are
  the last read message (the anchor an unread conversation is restored from).
  OSD popups are not
  replayed. Messages received while
  the client was offline are delivered by the server on reconnect and counted
  as unread in the new session (no MAM catch-up). The file also stores the
  owning account JID (`account`; legacy files without it still load), and
  `load_state(account)` ignores counters from another account, so switching
  accounts never keeps the previous account's tray blinking.
- Notifications: `showMessage()` for connection status, errors. The balloon
  mode is `notifications.popups` (`off`/`system`/`system_messages`, default
  `system`; a legacy bool is coerced by `tray.normalize_popups_mode`):
  `TrayIcon.show_message(..., kind="message")` is the incoming-message preview
  (shown only in `system_messages`), system balloons are hidden only in `off`.
  `MainWindow` re-applies the mode from `_on_settings_applied`.

## 12A. OSD Notifications (`ui/osd.py`)

- `OsdManager` owns a stack of translucent frameless always-on-top windows
  (`Qt.Tool | FramelessWindowHint | WindowStaysOnTopHint |
  X11BypassWindowManagerHint | WindowDoesNotAcceptFocus`) with an icon, bold
  title and word-wrapped body; clicking a transient one dismisses it (and may
  focus the chat), a **sticky** one stays and only its close button removes it.
  Frame and label children are mouse-transparent so drags and clicks reach the
  window itself; the close button (`#osd-close`, 24×24) is re-enabled and a
  press on its rectangle is routed to `_close()` in `mousePressEvent` (never to
  the notification's `_click()`), so the corner always dismisses. Each window is
  raised on show/restack. The bubble
  (rounded background using `appearance.osd_bg_color`/`osd_font_color`/
  `osd_opacity` and a 1px border) is drawn in `_OsdWindow.paintEvent`. When
  `compositing_available()` finds no X11 compositor (no `_NET_WM_CM_S0` owner)
  and the opacity is below 100 %, a desktop snapshot is painted under the
  bubble (`_grab_region`): it tries a region `QScreen.grabWindow(0, x, y, w, h)`,
  but a one-time probe compares it against `grabWindow(0)` cropped to the same
  area (`_region_matches`) and permanently falls back to the full-grab+crop path
  when the platform ignores the region offsets; the snapshot is refreshed on
  spawn, on preview drag and after every `_restack` (windows briefly hidden) so
  opacity still looks transparent rather than black. At 100 % opacity the whole
  rectangle is filled with the bubble color (straight corners) and no snapshot
  is taken. Wayland/unknown platforms always composite with plain alpha.
- All windows dock to a saved base position (`notifications.osd_x/osd_y`) and
  stack from it: top-down when `osd_topdown` is on (`osd_y` = top of the first,
  second below, third below that), otherwise upward with `osd_y` = the **bottom
  line** — each notification is anchored by its bottom edge (`stack_position`
  subtracts the window's own height), so a tall one grows upward instead of
  overlapping the notification below it or overflowing the screen; the
  draggable preview stores its bottom (`_preview_moved`). Positions are
  recomputed on add/dismiss; `stack_position()` is a pure function. The max
  on-screen count is `osd_max` (oldest is evicted; sticky windows are exempt)
  and each transient window auto-hides after `osd_duration` seconds. Hovering
  **any** OSD pauses the auto-hide timer of the whole stack
  (`_hovered`/`_pause_all`/`_resume_all`) and resumes it once the cursor leaves
  all of them. A click runs the notification's `on_click` and dismisses a
  transient bubble in a `finally` block, so a failing open can never leave the
  same OSD clickable; `MainWindow._osd_click` only raises an already current
  chat — an open but inactive chat is activated even while its read anchor is
  pending, and only an unloaded/absent tab is opened. A **sticky**
  OSD (`show_sticky(key, …)` / `update_sticky` / `dismiss_sticky`) never
  auto-hides, is updated in place via `_OsdWindow.set_text`, and calls its
  owner's `on_close` when dismissed; it backs the Digest plugin.
- Preferences → Notifications → OSD shows a draggable preview at the saved
  base position; dragging moves it by grabbing the mouse and calling
  `move()` on X11 (works even when the window manager ignores the
  `_NET_WM_MOVERESIZE` protocol, e.g. Trinity) or `QWindow.startSystemMove()`
  on Wayland, updates `osd_x/osd_y` in the shared
  `Config` (live, persisted on Save) and re-entry re-docks it to the saved
  position. The settings dialog is opened non-modally so the preview window
  keeps receiving mouse input (a modal `exec()` would block it).
- Triggers (all gated on `osd_enabled`):
  - `osd_message`: 1:1 and private-groupchat messages, only when the chat window
  is not the active window on that conversation.
  - `osd_typing`: a contact starting to compose (XEP-0085); only one OSD per
    continuous composing episode. Repeated `composing` stanzas are suppressed
    while the contact keeps typing; `paused`/`active`/`inactive`/`gone` ends
    the episode, so a later episode can notify again.
  - `osd_status`: `never` / `available` (crossings between online+chat and any
    other show) / `any` (every transition); skips the first presence per JID and
    the whole initial presence replay — `_presence_osd_grace_until` starts at
    login/`stream_resumed` and every newly-seen contact pushes it out by
    `_PRESENCE_OSD_TAIL_S` (2 s), and `_osd_status_seen` is cleared per session,
    so a slow or large roster is never a burst of OSDs. A presence from one of
    our own resources (the account's bare JID) never produces a status OSD or a
    contact online/offline sound.
  - `osd_conference`: `never` / `mention` (own nick in the body) / `all`.
  - `osd_file`: `_notify_osd_file(sender, filename)` entry point reserved for
    incoming p2p file transfers.

## 12B. Map window & geo: URIs (`ui/map_widget.py`, `include/geo.py`)

- **geo: links**: `geo:lat,lon;u=accuracy` URIs (RFC 5870) inside message
  bodies are linkified (`include/utils.tokenize_urls` → `geo_render` in
  `ChatThemeFactory._tokenize_urls`). With a resolvable message id the anchor
  carries it as `stanza:geo:<ref>/<urlenc>` (XEP-0308 corrections then update
  the already-open map in place); without one the href stays plain `geo:`.
  Both styles are intercepted like every other `stanza:` control link — the
  document-level click handler preventDefaults the anchor and the always-running
  scroll poll relays the reference as a `link_clicked`, so a geo click never
  resets the chat document. The QTextBrowser fallback linkifies geo: via
  `escape_body_with_geo`.
- **`GeoMapWindow`** (top-level `QMainWindow`, geometry persisted in
  `map.window`): a `GeoMapWidget` paints OSM raster tiles with a hand-rolled
  Web-Mercator projection (no WebEngine required) over a `QPainter` pass, then
  draws the accuracy zone (radius from `;u=` scaled by `meters_per_pixel`), the
  track polyline, a green start marker and a red current-position marker.
  Drag pans, wheel/double-click zooms (clamped 2–18, keep-anchor zooming),
  and a follow toggle re-centers on new fixes.
- **Live tracking**: clicking a geo: link seeds the window per
  `(chat, ref)`; `MainWindow._on_geo_message_corrected` feeds XEP-0308
  corrections whose bodies carry a geo: URI into the matching window
  (`update_position` → `Track.add_fix`, gap- and duplicate-filtered), and a
  correction without coordinates calls `mark_track_final()` (status-bar note,
  tracking stops). Speed = great-circle distance over time delta. The `Track`
  keeps at most 2000 fixes (oldest dropped), so a long live session stays
  bounded.
- **Tiles**: `TileLoader` (worker thread) fetches `{z}/{x}/{y}.png` with a
  browser-style `User-Agent`, ≤2 req/s pacing and retry backoff, into the
  on-disk LRU `TileCache` (`map.tile_cache_mb`/`tile_cache_days`). The cache
  and its 30-min prune timer are created lazily on the first map window
  (`MainWindow._ensure_tile_cache`); the decoded tile `QPixmap`s use a 32 MB
  in-memory LRU budget (`GeoMapWidget._MEM_PIXMAP_BYTES`), flushed by
  `set_zoom` on a zoom-level change. No tiles / empty `map.tiles_url`: the
  window still paints the markers, track, coordinates and status.

## 12C. Sound Notifications (`include/sounds.py`, `ui/sounds.py`)

- Themes live in `resources/sounds/<id>/default.cfg` (`[header] name`,
  `[sounds] event=file`); `include.sounds.discover_themes()`/`theme_sounds()`
  parse them. Events: `new_message`, `message`, `message_send`, `ft_start`,
  `ft_finish`, `contact_online`, `contact_offline`, `start` (unused).
- `ui.sounds.SoundPlayer` plays a theme's WAV for an event with one cached
  `QSoundEffect` per file; a no-op when Qt Multimedia is unavailable.
  `MainWindow._sounds` is created in `__init__` and re-themed in
  `_on_settings_applied`.
- Preferences → Notifications → «Звуки»: a «Звуковая тема» selector
  (`notifications.sound_theme`, default `default`), one checkbox per event
  (all off by default), two low-priority opt-ins and a note-icon preview button
  before each sound event that plays that event's sound from the currently
  selected theme. A low-priority opt-in is disabled while its parent
  (`sound_first_message`/`sound_any_message` for chats, `sound_muc_mention`
  for conferences) is off.
- Triggers (each gated by its `notifications.sound_*` flag):
  `new_message`/`message` via `MainWindow._notify_incoming_message` (1:1 and
  MUC private; called before the tab opens, so "no tab" → `new_message`,
  "tab open but unfocused" → `message`; carbons and the focused conversation
  are silent; a low-priority contact is silent unless
  `sound_low_priority_message` is on); `message` on a MUC mention of our nick
  (`chat_themes.mentions_nick`; a low-priority room needs
  `sound_low_priority_muc`); `message_send` from the 1:1/PM/MUC send,
  reply and edit handlers; `ft_start` on an incoming Jingle transfer start and
  `ft_finish` on its `done`; `contact_online`/`contact_offline` on a real
  presence transition, the first presence per JID after login being recorded
  silently (`_presence_sound_seen`, cleared on
  `session_started`/`disconnected`).
- **Call sounds** reuse the same player: `SoundPlayer.play_file(path, loop=True)`
  / `stop_file` loop a loose effect — the incoming 1:1 ringtone
  (`resources/sounds/effects/ringtone.wav`, while an `IncomingCallDialog` is
  open; gated by `notifications.sound_call_incoming`, default on) — and
  `include.sounds.call_tone_path("ringback"|"busy")` **generates** a
  call-progress tone WAV (`generate_tone_wav`): the ringback loops while an
  outgoing call is `ringing`, the fast-busy tone plays on a rejection
  (`decline`/`busy`/`reject`); both are stopped in `_on_call_ended`.

## 13. Icon Cache (`ui/icons.py`)

LRU cache for QPixmap icons:

- Max 512 entries
- No time-based TTL (icon files are immutable); `forget(path)` invalidates one
  file whose content changed under the same name (avatars)
- Eviction runs when the limit is exceeded (the stale-timer only runs when a
  TTL is configured)
- Methods: `get(path)`, `forget(path)`, `get_status_icon(show)`, `get_action_icon(name)`, `get_category_icon(name, size=16)`
- Status icons: `online`/`chat` use the green-bulb `jabber-online-green`/`jabber-chat-green` (16/32 PNG + SVG); the blue originals stay on disk
- Avatars are **not** cached as full pixmaps; the roster renderer caches only
  the scaled/rounded variant per `(file, size, radius)` (`RosterStyle._scaled`),
  with per-avatar `invalidate_avatar(path)` when one avatar changes (global
  `clear_pixmaps()` only for a full cache clear)
- Project-authored SVG icons live under `resources/images/scalable/<category>/`
  (`actions`, `categories`, `places`, `apps`); `include.constants.find_icon`
  resolves scalable first, then the sized dirs (larger 32/48 rasters before
  16/22), and `get_category_icon` renders the best source at the requested
  size. `find_icon_sized(name, size, dpr)` picks SVG first, then the smallest
  raster at least `size * dpr`, else the largest; `IconCache.get_icon` and
  `get_icon_pixmap` use it with the screen DPR, so 16-logical icons are sharp
  on 2× screens without an icon-resolution setting.

### 13.1 JID Input (`ui/jid_edit.py`)

`JidLineEdit` normalises a pasted or typed JID (`include.xmpp_uri.normalize_jid`):
the `xmpp:` scheme, a URI query and (by default) the resource are dropped and
the domain is lower-cased.  Because `QLineEdit` has no `insertFromMimeData`
virtual, the paste shortcut (`keyPressEvent`) and drops are normalised before
the insert, while a context-menu paste is normalised right after the menu
closes. `RoomJidEdit` additionally splits a pasted
`room@conf[/nick]` into the room (kept in the field) and its server (emitted
through `split`), so the create/join-conference and bookmark dialogs fill their
server widget; `split_jid` is applied again when the dialog collects its values.

## 14. XMPP Client (`core/client.py`)

### 14.1 Architecture

Wraps `slixmpp.ClientXMPP` through the `_StanzaXMPP` subclass (deterministic
direct-TLS ordering, STARTTLS enforcement, unusable `-PLUS` SASL filter). The
stream advertises the UI language (`i18n.current_language()`) as `xml:lang` and
`start_stream_handler` forces `peer_default_lang` to it, so outgoing stanzas
carry it and servers localize data forms (e.g. the MUC room configuration).
Registers XEP plugins (conditionally where noted):
- xep_0054 (vCard), xep_0045 (MUC), xep_0066 (OOB), xep_0085 (Chat State)
- xep_0184 (Receipts), xep_0224 (Attention), xep_0048 (Bookmarks)
- xep_0050 (Ad-hoc Commands), xep_0004 (Data Forms), xep_0049 (Private XML)
- xep_0030 (Service Discovery), xep_0128 (Disco Extensions), xep_0055 (Search)
- xep_0077 (Registration), xep_0092 (Software Version), xep_0199 (Ping)
- xep_0202 (Entity Time; the plugin's broken 1.17 responder is replaced by
  `JabberClient._on_time_request`/`_get_entity_time`)
- xep_0313 (MAM, pulls in xep_0059/xep_0297); optional XEP-0431
  full-text form field is used by the History Manager when
  `urn:xmpp:fulltext:0` is advertised
- xep_0280 (Message Carbons), xep_0060 (PubSub), xep_0163 (PEP)
- xep_0065 (SOCKS5 Bytestreams — file-proxy discovery)
- xep_0198 (Stream Management; `connection.stream_management`)
- xep_0352 (Client State Indication; `connection.csi`)
- SASL mechanism is **not forced**: slixmpp selects the strongest. On TLS 1.3
  without Python `tls-exporter` support, `*-PLUS` mechanisms are dropped to
  avoid an invalid channel binding and a transient auth failure.
- XEP-0393 Message Styling advertised via disco feature `urn:xmpp:styling:0`
  (parsed by `xmpp/message_styling.py`; toggle in Preferences → Chat)
- XEP-0461 Message Replies advertised via disco feature `urn:xmpp:reply:0`
  (manual `<reply/>` handling in `client._on_message`/`_attach_reply` —
  slixmpp has no plugin for it)
- XEP-0444 Message Reactions advertised via disco feature
  `urn:xmpp:reactions:0` (manual `<reactions/>` handling in
  `client.send_reactions`/`_build_reactions`/`_reactions`; slixmpp has no
  plugin for it)

### 14.2 Message Carbons (XEP-0280)

- Register/modified via the `xep_0280` plugin; `<enable/>` is sent right after
  initial presence when `connection.message_carbons` is on (default), disco
  feature `urn:xmpp:carbons:2` added by the plugin on bind.
- `carbon_received`: the forwarded inner `<message>` (parsed with
  `_carbon_inner`, wrapped into a `slixmpp.Message`) flows through the same
  `_message_fields` extraction as direct messages and is emitted as
  `message_received(..., carbon=True)`. UI renders/stores it like any incoming
  message (vCard fetch skipped).
- `carbon_sent`: emitted as `message_carbon_sent(to_bare, body, ts,
  stable_id, reply_to, reply_id)`; MainWindow shows it as an outgoing "Me"
  message in the target chat and stores it in history, so every device keeps
  the same conversation view.
- A bodyless forwarded copy (a receipt, chat marker or other non-message
  payload) is ignored by both carbon handlers; it must not become an empty
  outgoing "Me" row.
- Non-`chat`/`normal` forwards (e.g. groupchat) are ignored, and nothing is
  ever re-forwarded/acknowledged in response to a carbon.
A conference private-message carbon keeps its `room/nick` key: received
copies are emitted as `muc_private_message` and sent copies as
`muc_private_carbon_sent`, so they never appear in the room's public chat.

### 14.3 Message Displayed Synchronization (XEP-0490)

- Own "displayed up to" state is tracked per chat (`_mds_last_sid/…_id`) from
  the genuine server `stanza-id` of received 1:1 / PM / MUC messages and
  published to the private PEP node `urn:xmpp:mds:displayed:0` (item id = the
  chat's JID, payload `<displayed><stanza-id by=… id=…/></displayed>`).
  XEP-0490 §4.2 authority: `by` is the bare room JID for public conferences
  and our bare account JID for 1:1 chats and room private messages. A room
  message without a stanza-id (an older server/room that does not assign one)
  is neither tracked nor published; local message/origin ids are never used.
  Incoming payloads must carry exactly one `<stanza-id/>` with `id` and `by`,
  the PEP notification must originate from our bare JID, and `by` must match
  the conversation's expected authority; malformed, missing or foreign
  authority points are ignored (`MainWindow` passes its conference classifier
  to the client). Publish-options
  (persist/max/send-last/access=whitelist) are attached when the server
  advertises `http://jabber.org/protocol/pubsub#publish-options`.
- **Server-assist**: when the server announces `urn:xmpp:mds:server-assist:0`,
  a single message to the chat's bare JID carries both a XEP-0333
  `<displayed id=…/>` marker and the MDS `<displayed>` element (verified not
  to be an otherwise-empty message); otherwise plain PEP publication is used.
- Triggered from `MainWindow` when a chat becomes the focused tab
  (`_on_tab_focused`) or receives a message while active.
- Incoming PEP events (`type=headline`, `from` = own bare JID, bodyless) are
  delivered through the shared "PEP Event" `MatchXPath` stanza handler (same
  routing as the extended-presence notifications, §14.10.1 — slixmpp's
  `message` event requires a `<body>`); a catch-up fetch after bind also
  applies remote displayed states (`mds_displayed(chat_jid, sid)` event):
  the chat JID is resolved to our conversation key (a private message keeps its
  own key, a full address collapses to the bare JID) and the remote `sid` is
  resolved in the local archive — a device at or beyond our newest message
  clears the unread/mention counters and moves the read anchor to it, while a
  device behind us clears only the read prefix (`_apply_mds_partial`): the
  anchor moves to its point and unread is recounted after it, keeping newer
  messages unread. An id we never stored is not treated as "seen everything"
  (with separate local archives that would erase a valid block); it is logged
  and ignored. The server XEP-0359 `stanza-id` is stored in its own
  `stanza_id` column (live 1:1/MUC, PM, carbon, replay and MAM) and rendered as
  `data-stanza-sid`; `data-stanza-id` remains the control ref. The MDS
  published point is always a genuine XEP-0359 `stanza-id`: the scroll poll
  reports `sid` only from `data-stanza-sid` (never the local
  `data-stanza-id`/`origin-id`) and `_mds_point_sid` uses only a stored
  `stanza_id` (no `archive_id`/`origin_id` fallback). An unknown
  RSM `after` makes a server return the first archive page, so a local id must
  never become the shared cursor. An id that exists locally only as an
  `origin_id`/`message_id` is invalid (`timestamp_for_server_ref` matches
  archive/stanza ids only; `timestamp_for_ref` still resolves any ref for
  replies/jumps), so an old origin-only point never anchors unread or becomes
  an RSM cursor. The read anchor is the newer of `read_ts` and `seen_ts`: a
  partial-progress point older than the displayed point cannot leave unread
  messages before it. `ChatWidget.at_bottom` is false while a programmatic
  scroll/anchor restore is suspended, so a transient bottom cannot publish a
  displayed point before the anchor paints. A remote state
  also seeds the read anchor and starts `_reconcile_mds_unread`: it walks the
  archive forward from the shared displayed timestamp, or from the local
  read/seen point when the shared id cannot be resolved, and from the newest
  local row when there is no read state at all (RSM `after` only when no
  timestamp exists), stores the ordinary gap too (including outgoing messages
  written by another resource while this device was offline), counts the
  incoming rows after the displayed point and creates the unread block;
  replay/MAM copies
  deduplicate, so both clients show the same unread block. The forward fetch
  follows the XEP-0313 RSM cursor page by page (`<fin complete>`/`<last>`)
  until complete or a page cap, instead of stopping at the server's first
  250-result page. A chat with no shared/read point gets a history-only gap
  sync on open from its newest local row (throttled by
  `_HISTORY_GAP_INTERVAL_S`) and never invents unread. The rebuild also runs for a
  non-zero local block and when the local read timestamp equals the displayed
  point (only a strictly newer local point skips it), so a stale block is
  corrected. A server-assist XEP-0333 marker with an embedded MDS payload is
  applied as MDS as well. No chat status line is shown. `_mds_apply_remote`
  skips an equal state for live PEP events and any sid this client published
  itself (`_mds_own_sids`); the startup catch-up uses `force=True` so an equal
  point still triggers the rebuild. A forced rebuild uses the **newer** of the
  shared and the local `seen_ts`/`read_ts` point: when the local point is
  newer it rebuilds from that timestamp and republishes it (repairing a stale
  shared node), when it is older **or equal** the shared point wins (an equal
  point still rebuilds: new messages may exist only on the server — rbook
  showed 5 while walkbook had 24; it also covers a 1:1 chat with a non-zero
  local block without opening it). Startup work is bounded:
  `MainWindow._run_mds_clamp`/`_run_mds_reconcile` share `_mds_semaphore`
  (`_MDS_CONCURRENCY`, 3); a non-foreground key only stores its displayed sid
  as a pending anchor and starts no per-chat MAM query, while an
  open/joined/bookmarked/unread chat runs immediately. The account-wide pass
  below finds the messages for quiet chats. An unresolved shared id is
  never "local newer": the gap is fetched from the local tail (or with MAM
  `after_id` only when there is no local point), and the unread count falls
  back to the local read point (or the MAM page when there is no local point),
  so an old/pruned/origin id cannot resurrect read rows or redirect the query
  to the first archive page. The forced pass also
  rebuilds a 1:1 chat with no local unread block when the shared point is
  ahead (an offline device: rbook showed only the 5 live messages while
  walkbook/monocles showed 30), and runs for every chat with a shared point on
  a fresh device. It skips a room that is not joined when `_is_conference_jid`
  recognises it (active/known/bookmarked, a configured conference service or a
  `conference.`/`muc.`/`rooms.` domain), so an old unjoined room (`bimroom`) is
  never rebuilt as a 1:1 and does not become invisible unread; the join path
  reconciles it once the room is live. A normal join/open leaves a strictly
  newer local point alone but republishes it. History counts exclude our own
  MUC echo (`count_incoming_after(..., exclude_sender=...)`), and visible
  unread matching uses every stable id (`data-stanza-id`/`data-stanza-sid`/
  `data-reply-id`), not only the preferred reply ref.
- **Account-wide offline catch-up**: `core/sync_state.py` stores the account's
  forward MAM cursor (`sync_state.json`, per-profile, 0600). On login
  `JabberClient.sync_global_mam()` queries the account's **own archive**
  without `with_jid` from that cursor, groups each page by conversation
  (1:1 bare JID, groupchat room; an ambiguous MUC PM stays on the join/open
  path), stores one batch per affected chat and advances the cursor after the
  page. `MainWindow` recomputes only the affected counters with
  `effective = max(local read/seen point, remote MDS displayed point)`: rows
  after it are unread, a remote point in the middle clears only the prefix,
  and an unresolved remote id never clears a block. A quiet contact therefore
  costs no SQLite open or MAM query; the per-chat path remains for open/
  joined/bookmarked/unread chats, ambiguous displayed ids and servers without
  global MAM. A first run without a cursor starts from the newest local row
  when local history exists; otherwise it seeds the cursor at the newest server
  point and treats old server history as read (loaded on demand). It never
  walks every old read anchor; the legacy per-chat pass is only a fallback for
  servers without account-wide MAM. MDS displayed points are collected during
  the pass and applied afterwards from local history without per-chat MAM.
  The SQLite pool keeps four connections with a 512 KiB page cache and is
  closed/trimmed after the startup pass.
  [`tests/test_global_mam_sync.py`]
  Partial progress made by
  `_apply_visible_unread` is published through the same throttled timer, so
  opening a chat can advance the shared displayed point without a scroll poll.
  When the visible reconciliation clears the unread block on the active tab at
  the real bottom, the read/seen anchor moves to `ChatWidget.read_anchor()` —
  the newest row, including our own MUC echo — and that row's server
  `stanza-id` is published (not the topmost visible unread row); an older
  `seen_anchor` or queued publish never rolls the shared point back, and
  startup MDS application keeps a newer local point. A reply sent from another
  client (smartwatch/phone carbon or MUC echo) advances the anchor only when
  this Stanza tab is active and scrolled to the bottom; otherwise the anchor
  stays put until a client publishes the later displayed point.
  Auto-joined rooms use
  the forced pass too. A MAM gap sync owns the chat until the stored rows are
  complete: `_history_sync_pending`/`_history_reload_pending` pause
  unread/seen/bottom reconciliation on the stale first window, and
  `_reload_chat_after_sync` force-reloads the open chat with the refreshed read
  anchor afterwards (the pravda 113-unread race). On login `MainWindow` seeds
  `_mds_local` from the persisted unread state (`client.set_displayed_state`),
  so the catch-up does not wipe restored unread while a newer remote state still
  clears it. Config `chat.message_displayed_sync` (default on); the account-wide
  MAM catch-up still runs when MDS is disabled, using local read points only.
- **History behind an open tab**: the join-time room replay arrives as
  **delayed** groupchat messages; a XEP-0203 `<delay/>` is the reliable history
  signal (old servers send it without `<archived/>`, and it is read from the
  XML since `xep_0203` is not registered), so it is stored without rendering,
  sound, OSD or unread counters. The MAM backfill likewise stores rows while
  the tab is open. `ChatWidget.schedule_tail_refresh` /
  `refresh_tail_if_newer` reloads the window when the stored newest is newer
  than the rendered one — only for the visible, not-user-scrolled conversation
  (a genuine `last_seen` scroll-up, cleared at the bottom; a transient
  non-bottom state while the page loads does not block it), preserving the
  unread boundary and the bottom position. A replay with no archive id forces
  the reload (it is usually older than the tail this client already has); a
  MAM page does not. A suspended tab defers it to
  `resume`, a background tab is left to its next open. A MAM query is skipped
  for a room whose known disco features lack `urn:xmpp:mam:2`, and a failed
  query marks the room archive-less for the session (`mam_unavailable`);
  `set_server_archive_available(False)` then disables only the server paging,
  so scrolling up still loads the local SQLite pages (never blocked by
  `_server_exhausted`). A near-top before the first window is applied
  (`_initial_load_done`) does nothing, so opening a room never issues a
  premature MAM request. `history._insert`
  repairs a stale timestamp on an archive/origin/message-id match (never the
  body), so a row stored with a wrong timestamp cannot keep the tail hidden.
  A groupchat message's stable id is its `origin-id` (then the room
  `stanza-id`, the MAM archive id and the stanza `id`); the MUC MAM parser and
  join-replay writer use the same priority, so live and MAM copies share the
  sender's origin id when present. `history._insert` never treats the mutable
  XMPP `message_id` as identity (bot `request_N` ids repeat across days):
  server `archive_id`/`stanza_id` are the strong identity, an `origin_id`
  match requires body/time validation (a fallback `origin_id == message_id`
  merges only within 300 s), and a different body is never merged except the
  omemo fallback upgrade; unambiguous live/MAM copies merge by
  direction/sender/body within 5 s (0.2 s when both are id-less), with the
  archived timestamp kept. Conflicts/ambiguities are logged and left distinct.
  The read-side `history._entry_key`/`ChatWidget._entry_key` keep non-UUID
  fallback origin ids with content/timestamp too. An archived row without an
  id match adopts one id-less twin (same direction/sender/body) and repairs
  its timestamp instead of duplicating an older build's live copy. Rows carry
  `source` (`live` or `archive`); distinct archive ids are never collapsed.
  The `user_version = 3` migration merges existing live/MAM pairs; version 4
  collapses legacy id-less live/archive near-duplicates; version 5 repairs
  rows damaged by the old reused-`message_id` merge (numeric microsecond
  archive/stanza id disagrees with `timestamp` by >5 min and a numeric
  `origin_id` was replaced): restores the archive timestamp/origin fallback,
  clears copied metadata, records `history_repair.start_ts`, and
  `MainWindow._load_history_async` schedules `_repair_history_from_mam`
  (`fetch_history_mam_after_bounds`, max_pages 200) to refill lost messages;
  completion clears the marker and reloads the active tab or tail-refreshes a
  background tab (an active tab scrolled up by the user defers that forced tail
  refresh until reaching the bottom or refocusing, instead of resetting its
  loaded older window; incomplete walks retry on a later load).
- **Partial progress**: the scroll poll returns all visible message refs, but
  the divider moves only on focus/activation, the start of an upward user
  scroll away from the bottom, or reaching the bottom (`anchor_update_action`,
  `ChatView.request_anchor_update`); a downward read keeps it static.
  `ChatWidget.mark_visible_unread` removes exactly those unread rows and the
  counter updates on every scroll report; the rendered divider moves only when
  a one-shot `move_divider` permission was set by focus/activation or an
  upward-scroll start. `_apply_visible_unread` is counter-only
  (`move_divider=False`). The count comes from the deduplicated chronological
  unread suffix (live+history copies count once, outgoing is excluded). The seen anchor is the topmost
  visible unread message; a fully visible block becomes zero at once, and
  messages above the viewport are not subtracted. It advances only while the
  view is scrolled up (`ChatWidget._on_last_seen`), so the transient bottom of
  an anchor restore never marks the newest message seen. It is **monotonic**;
  the persisted `seen_*` unread-state fields hold the topmost point and are
  preferred when reopening; reaching the bottom publishes at once. A delayed
  message older than the read/seen point belongs to chronological history and
  does not create unread.

### 14.4 Last Message Correction (XEP-0308)

- Any own message can be edited: Ctrl+Up in the input starts editing the last
  one, Ctrl+Down cancels an active edit, and the message menu adds "Edit" for
  our own messages. Edit requests are
  **not** routed through in-page navigation (which resets the chat document in
  some WebEngine setups): the menu button stores the referenced id in
  `window.__stanzaEditRef`, the always-running scroll poll
  (`_poll_scroll_position`) returns it, and `_on_scroll_position` forwards it
  as a `stanza:edit:<id>` ``link_clicked`` (deduplicated) into
  `ChatWidget._begin_edit` — the same Python-only path Ctrl+Up uses. The edited
  body loads into the input with a cancelable "Editing…" banner; sending emits
  `message_edit_sent` and the client attaches
  `<replace xmlns='urn:xmpp:message-correct:0' id='…'/>` as the first child
  (with a fresh stanza id). After every handled click a content probe
  (`_schedule_content_probe`/`_verify_after_click`) re-renders the window via
  `document_lost` if the conversation ever vanished.
- `send_message`/`send_muc_message` accept `replace_id`; `edit_message()`
  wraps them. Received corrections (1:1 and MUC) are matched by the referenced
  id and, with `chat.allow_incoming_edits` on (default), replace the original
  message in the chat and history (body updated, `edited` flag, message_id
  column); with the toggle off they are delivered as ordinary new messages.
  Corrections made from another of our resources arrive as XEP-0280 carbon
  **sent** copies and are applied as edits (a carbon **received** correction
  behaves like a direct incoming one). MAM pages are scanned for `<replace/>`
  rows and applied after the page is stored (`_mam_rows` `replace_id` →
  `_apply_mam_edits`; an orphan correction is kept as a new edited message and
  logged `EDIT[orphan]`). A **live** correction whose target is not local is
  appended the same way (`_apply_or_append_correction`/
  `_apply_or_append_muc_correction`, logged `EDIT[orphan-live]`; an incoming
  one also bumps unread), so a duplicate is preferred over losing the new
  version. A join replay buffers an archived correction with its `replace_id`,
  stores the originals first and applies the edits after the batch
  (`_flush_muc_replay` → `_apply_mam_edits`); a MUC row also keeps the raw
  stanza `id` in `message_id`, so a `<replace id>` naming it resolves.
  Outgoing messages carry an XEP-0359 `<origin-id/>` equal to the
  stanza id so peers can target them reliably; a peer that uses its own local
  id (Monocles) cannot be matched and its correction lands as a new message.
  `replace_message` matches message/origin/archive/stanza ids.
- Replaced messages render a large bold «✎» at the very end of the edited
  phrase (`render_message(edited=True)`, i18n tooltip;
  `data-stanza-outgoing`/`data-edited` on the wrapper drives the menu).
- The same message menu carries "Copy" and "Forward". For a media message the
  URL is hidden behind the preview, so the menu prefers the original media URL
  (`wrap.querySelector('[data-media-url]')`) over the visible SIMS label
  ("name · size") — Copy, "Forward" and «В заметки» all use
  `mediaUrl || body`. "Forward" stores the whole message
  (`[time] sender: text`, or `[time] sender: <media-url>`) in
  `window.__stanzaForwardRef`; the scroll poll delivers it as a
  `stanza:forward:<urlencoded>` ``link_clicked`` and
  `ChatWidget._handle_forward_uri` emits `share_requested` — the same
  `ShareDialog` flow as a URL/media/selection share (never navigation);
  `MainWindow._resolve_share_media` extracts the URL from that composed text to
  attach the SIMS metadata.

### 14.4.1 Message Retraction (XEP-0424)

- Our own messages can be retracted from the message menu's "Delete" item or
  the inline "✕" button between Reply and the menu button (`a.action-delete`,
  present in both the incoming and outgoing skin templates; the page CSS
  `.stanza-message:not([data-stanza-outgoing="1"]) …` hides it for foreign
  messages, so our own live MUC echoes and archive replays both show it).
  Both keep the click in-page (`window.__stanzaDeleteRef`
  via the `_ACTION_JS` handler + scroll-poll relay, `stanza:delete:<id>`), so the
  chat document is never reset. `ChatWidget._handle_delete_uri` optionally asks
  for confirmation (`chat.confirm_retraction`, default off) and emits
  `message_retract_sent`.
- `client.send_retraction` sends `<retract xmlns='urn:xmpp:message-retract:1'
  id='…'/>` (the room `stanza-id` in MUC, the message `id` in 1:1), a
  `<fallback xmlns='urn:xmpp:fallback:0' for='urn:xmpp:message-retract:1'/>`,
  a generic fallback `<body>` and a `<store xmlns='urn:xmpp:hints'/>` hint; the
  message is replaced locally with a tombstone and its wrapper gains
  `data-retracted="1"`, so the page CSS hides the inline "✕" and the menu JS
  omits both "Изменить" and "Удалить". The client advertises
  `urn:xmpp:message-retract:1` and accepts the legacy `:0` namespace on receive.
- Incoming retractions are routed by dedicated handlers (`message_retracted`,
  `message_retracted_own`, `groupchat_message_retracted`) — the fallback body is
  never rendered. With `chat.allow_incoming_deletions` on (default) the target
  message becomes a tombstone ("Сообщение отозвано"); off it keeps its body and
  gains a "✕" marker like the «✎» edit marker. A retraction is only applied when
  it comes from the original author.
- History gains `retracted`/`retract_marker` columns and `retract_message()`;
  `<retracted/>` tombstones found in MAM results are stored with `retracted=1`
  and render the same notice.

### 14.4.2 Moderated Message Retraction (XEP-0425)

- A MUC moderator (role `moderator` or affiliation owner/admin) can retract
  another participant's message. `MainWindow._apply_muc_admin` also calls
  `_apply_muc_moderation`, which resolves `client.room_supports_moderation`
  (disco#info, cached, `urn:xmpp:message-moderate:1`) and enables
  `ChatWidget.set_moderation_enabled` for the tab; the view updates existing
  rows/`data-moderatable` nodes in place and does not re-render, so a late disco
  answer cannot move the scroll. The message menu then shows
  "Удалить (модерация)" on incoming messages that carry a server `stanza-id`
  (`data-moderatable="1"`).
- The click is relayed in-page (`stanza:moderate:<id>` via the `_ACTION_JS`
  handler + scroll-poll, `window.__stanzaModerateRef`). `ChatWidget.
  _handle_moderate_uri` opens a single `_ModerateDialog` (confirmation text +
  optional reason), then emits `message_moderate_sent(room, id, reason)` →
  `client.moderate_message`, which sends `<iq type='set'><moderate id='…'
  xmlns='urn:xmpp:message-moderate:1'><retract
  xmlns='urn:xmpp:message-retract:1'/><reason/></moderate></iq>` and emits
  `moderation_failed` on an error.
- The room's groupchat broadcast carries a normal XEP-0424 `<retract>` with a
  nested `<moderated by='…' xmlns='urn:xmpp:message-moderate:1'/>` and a
  `<reason/>`. It is bodyless, while slixmpp's MUC handler requires a `<body>`,
  so dedicated `MatchXPath` matchers (`{jabber:client}message/{urn:xmpp:
  message-retract:1|0}retract` → `_on_bodyless_retract_stanza`) route it to
  `_on_groupchat_message` (messages with a fallback `<body>` take the normal
  path and are skipped there). It is only accepted when it comes from the MUC
  service itself (`from` is the bare room JID), never from an occupant. The
  tombstone renders "Отозвано модератором" with the reason, and history stores
  the reason and moderator (`retract_reason`/`retract_by`).
  `chat.allow_moderation` (on by default) chooses between the tombstone and the
  "✕" marker.

### 14.4.3 Message Reactions (XEP-0444)

- The first situational message action is a smiley (`a.action-react`, inserted
  before Reply in every skin template) whose click is kept in-page
  (`window.__stanzaReactRef` through the `_ACTION_JS` handler and the
  always-running scroll poll, `stanza:react:<id>`), so the chat document is
  never reset.
- The view reports the button rectangle (`getBoundingClientRect` → the
  `reaction_anchor` signal), scaled from CSS to the view's logical pixels
  (`view.width()/innerWidth` = the chat zoom) and mapped to screen coordinates,
  so `ChatWidget.reaction_requested(jid, ref_id, x, y, w, h)` carries the rect.
- `MainWindow._on_reaction_requested` opens
  `ui/emoji_picker_dialog.EmojiPickerDialog` as a frameless `Qt.Popup` anchored
  to the 🙂 button through `MainWindow._place_popup_above` →
  `ui/popup_position.popup_position` (pure, tested): the side is chosen by the
  room, the popup is adjacent to the button and never covers it, left edges
  aligned and — when that overflows — right edges, then clamped to the screen.
  The popup re-anchors whenever it is shown or resized
  (`EmojiPickerDialog.reposition`, set by the owner), so it stays adjacent once
  its real size has settled. It shows a search field, a
  «Недавние» (Recent) area above the tabs and the eight
  `include/emoji_data.py` category tabs below it. Emoji are rendered with an
  auto-detected colour-emoji font (`emoji_font_family`, tried in order
  Noto Color Emoji / Apple Color Emoji / Segoe UI Emoji / Twemoji / Symbola…),
  used both for the grid buttons and, via the page CSS, for the chat chips.
  Clicking an emoji emits `emoji_chosen` → `_apply_reaction`, which appends the
  emoji to our current set for that message, remembers it in `emoji.recent`
  (config) and re-sends the full set. A «Убрать реакцию» button (shown when we
  already reacted) clears it.
- Reactions are sent as a bodyless
  `<message><reactions xmlns='urn:xmpp:reactions:0' id='<target>'><reaction>😀
  </reaction>…</reactions></message>` (1:1 `type='chat'`, MUC `type='groupchat'`)
  by `client.send_reactions` (a thin wrapper over `client._build_reactions`,
  which builds the stanza without sending it — used by tests like
  `_build_retraction`); an empty set removes our entry. The `id` is the
  referenced message's `origin-id`/`id` (1:1) or server `stanza-id` (MUC).
- On receive, `_reactions()` parses the stanza and the bodyless `MatchXPath`
  handler routes it (`_on_message` → `message_reactions`; `_on_groupchat_message`
  → `groupchat_message_reactions`, carrying the reactor's XEP-0421 occupant-id)
  and returns before any body is rendered, so a MUC reaction never appears as an
  empty groupchat message; a reactions message that also carries a fallback
  `<body>` is delivered by slixmpp's own `message`/`groupchat_message` event and
  skipped by the bodyless handler to avoid handling it twice.
  `MainWindow` persists it with `history.set_reactions` (matched by
  `message_id`/`origin_id`/`stanza_id`/`archive_id`) and refreshes the open tab
  in place via `ChatWindow.update_reactions` → `ChatWidget.set_reactions`; the
  DOM lookup matches `data-stanza-id`, `data-stanza-sid` and `data-reply-id`.
  MAM reaction stanzas are collected by `_mam_rows` and applied to the target
  after the page is stored, so offline reactions are recovered.
- Each reactor's set **replaces** its previous set (keyed by occupant-id in MUC,
  else nickname/JID). Chips are aggregated by `ChatWidget.compute_reactions`
  into `{emoji, count, mine, title}` and rendered as `.stanza-reaction` spans
  under the body by `chat_themes._render_reactions_chips` (sorted by count
  desc, capped at `_MAX_REACTION_CHIPS` = 6 with a "+k" chip; the tooltip lists
  the reactors and their timestamps). The chips are indented to line up with the
  message text (past the avatar in `minimal-mod`, under the body box in
  `candy`). Clicking a chip is context-sensitive: our own (`data-mine="1"`)
  removes just that emoji (`stanza:unreact:<id>/<emoji>`), a foreign one adds
  the same emoji from us without opening the picker
  (`stanza:react-like:<id>/<emoji>` → `reaction_like_requested` →
  `MainWindow._on_reaction_like_requested` → `_apply_reaction`). The "+k"
  overflow chip (`data-reactions-more="1"`) opens
  `ui/reactions_list_dialog.ReactionsListDialog` via `stanza:reactions:<id>` →
  `reactions_list_requested(jid, ref_id)`. The list is flat and newest-first;
  each row is a custom widget (reactor nick/JID with the date/time beneath on
  the left in the normal font, the emoji on the right drawn with `emoji_font`).
  `ChatView.update_reactions` re-pins the view to the bottom when a reaction
  grows the last message (so the "jump to end" button does not appear for a
  message the user was reading at the end). The QML delegate reserves a fixed
  20 px `reactionSlot` after content and before quick responses; its inactive
  `reactionsLoader` leaves an empty slot rather than collapsing, so reaction
  add/remove never changes delegate height, `lastItemBottomPx`, scroll position
  or the viewport; the clipped `Flow` shows up to `reactionChipLimit` (6) chips
  plus `+N` opening `stanza:reactions:<ref>` → `ReactionsListDialog`. All these
  relays fall back to `data-reply-id` when `data-stanza-id` is missing. History
  stores reactions in the `reactions` JSON column (SQLite migration).
- A third floating button (`♥`, right of `▼ N` in `#stanza-fabs`; see the
  jump-to-bottom bullet) counts the reactions **others put on our own
  messages**. `MainWindow._reaction_pending` maps each chat-tab key to an
  ordered `{ref: count}` (session-only). Each XEP-0444 update reads the
  reactor's previous emoji set (`_reactor_set`) and adds the size delta
  (`_note_reaction_delta`: +5 for five new, −2 for two removed, clamped at 0)
  only when the reactor is not us (`_reaction_is_mine`) and the reacted message
  is ours (`_is_own_message`, via `history.entry_by_ref`). 1:1 reactor
  identities are the bare JID (`Me` for us), so live full-JID and MAM bare
  entries merge; legacy duplicates are merged on read. A reaction on an already
  visible own message is not queued, and viewport/settle, scroll and bottom
  reports clear pending refs whose messages are visible. The total is pushed
  to the tab (`ChatWindow.set_reaction_pending` →
  `ChatWidget.set_reaction_pending` → `ChatView.set_reaction_count`, mirrored
  on open by `_focus_chat`) and shown as `♥ N` (capped `99+`, hidden at 0). A
  click jumps to the first pending message and clears that message's count in
  one batch (`ChatWidget._jump_to_next_reaction` → `reaction_seen` →
  `MainWindow._on_reaction_seen`); the button stays while other messages remain.
  It decreases by clicking or when the reacted message becomes visible.
  [`tests/test_reaction_button.py`]

### 14.4.4 Quick Response (XEP-0439, Deferred)

- `_quick_response()` parses direct `<response value label xml:lang>` and
  `<action id label>` children in `urn:xmpp:tmp:quick-response` from live
  1:1, MUC, private, carbon and MAM messages. The result is carried as a
  `quick_response` dict through the message events and stored in a SQLite
  `quick_response` JSON column (with migration).
- `chat_themes._render_quick_buttons` draws response and action anchors under
  the body. The hrefs are
  `stanza:quick:response/<ref>/<value>/<lang>` and
  `stanza:quick:action/<ref>/<id>`; the WebEngine handler relays them through
  `window.__stanzaQuickRef` and the scroll poll, while the `QTextBrowser`
  fallback uses its normal `anchorClicked` signal. The QML quick buttons call
  `ChatQmlBridge.openLink`, whose queued `linkClicked` runs after the click
  event unwinds, so `set_quick_responses` (collapsing the response `Repeater`)
  and an outgoing 1:1 row append cannot destroy the clicked delegate during
  event dispatch. All `stanza:` controls are preventDefaulted and never
  navigate the chat document.
- A response is sent as a plaintext body copying the response's `xml:lang`;
  an action is sent as a bodyless `<action-selected xmlns='urn:xmpp:tmp:quick-response' id='…'/>`
  through `JabberClient.send_quick_action`. `MainWindow` shows/stores the
  outgoing response like any normal message.
- Response prompts follow the XEP's "most recent text" rule per sender: in a
  1:1 only the newest incoming text message exposes its responses, while in a
  MUC each sender keeps its own newest prompt, so another participant's answer
  never hides a bot's poll. A newer text message from the same sender without
  responses hides that sender's old prompt; actions remain available on all
  messages. A clicked response is removed from that tab's active set.
- The fallback view renders the same buttons (it cannot remove an older
  response block without rebuilding the document); WebEngine removes stale
  response blocks through `ChatView.set_quick_responses`.

### 14.4.5 OMEMO Encryption (XEP-0384 / XEP-0420 / XEP-0380)

- Optional end-to-end encryption supporting both legacy OMEMO 0.3
  (`eu.siacs.conversations.axolotl`, `oldmemo`) and OMEMO 2
  (`urn:xmpp:omemo:2`, `twomemo`). The stack (`slixmpp-omemo` + `python-omemo`
  + a backend + `cryptography`) is detected at runtime by **importing** each
  component (`stanza_im/xmpp/omemo/availability.py`), so a package that is
  present but whose transitive dependency is missing (e.g. `oldmemo`/`twomemo`
  need `xmlschema`, which some distributions do not pull in) is reported by its
  root cause rather than only by the top-level module. When a package is
  missing the feature is disabled and reported in three places: a detailed
  `logger.warning` at startup (the missing import modules and an `apt install`
  hint), a red notice on the Preferences «OMEMO» tab (kept enabled so the
  reason is readable — a distribution-neutral «OMEMO недоступен» plus the
  missing Python modules, with no install command, since the client runs on
  many platforms) and an «OMEMO» row on Help → About. The chat/roster entries are hidden; an
  unexpected init failure is logged briefly (no traceback at WARNING).
- A peer's device list may contain `label`/`labelsig` (non-standard in legacy
  OMEMO 0.3, standard but unknown to older OMEMO 2 schemas). The plugin strips
  them for the legacy parser and retries without them when an old OMEMO 2
  schema rejects them, so the device ids survive (labels are display-only and
  fall back to aliases/learned names); a logging filter reduces a malformed
  list to a one-line warning.
- The `xep_0380` (EME) plugin is registered and OMEMO messages carry
  `<encryption xmlns='urn:xmpp:eme:0' namespace='…' name='OMEMO'/>`. The
  `xep_0384` plugin is registered only when available; disco advertises
  `eu.siacs.conversations.axolotl` and `urn:xmpp:omemo:2`.
- Keys are per profile (`omemo.json` in the account data dir, 0600). The
  concrete plugin (`plugin.py`) supplies the storage and the trust policy:
  BTBV (`omemo.blind_trust`, default on) blindly trusts new devices and warns;
  strict mode distrusted undecided devices so only manually trusted devices
  receive messages.
- `slixmpp-omemo` 2.2.0 does not implement Stanza Content Encryption, so the
  `urn:xmpp:sce:1` `<envelope/>` (content + `rpad` + `from`/`to` affixes) is
  built and parsed by `sce.py`; `OmemoManager.encrypt`/`decrypt` feed it to the
  session manager for `omemo:2` and reuse the plugin for device lists, bundles
  and trust.
- Sending: `client.send_omemo_message`; the 1:1 send handler routes to it when
  `omemo.chat_mode(jid) == "omemo"`. Receiving: `_decrypt_and_dispatch`
  decrypts 1:1/carbon/MUC stanzas and re-enters the normal paths with an
  `encrypted` flag; the flag and the namespace are stored in the new `history`
  `encrypted`/`encryption` columns and a lock is rendered before the body.
  XEP-0280 sent carbons of encrypted messages are decrypted too
  (`_on_carbon_sent` → `_omemo_sent_carbon` → `_emit_1to1_sent`) and shown as
  our own outgoing message in the target chat instead of the fallback text.
  `decrypt` tries every `<encrypted>` element (OMEMO 2 and legacy) until one
  has a key for this device; the SCE `<to>` affix may name the peer in a sent
  carbon. Bodyless per-device self copies from Conversations/Monocles are
  transport metadata and are ignored silently. MAM pages are decrypted for
  **1:1** OMEMO rows before storing (`_decrypt_mam_rows`): the fallback body is
  replaced by the plaintext and the row is marked `encrypted`/`omemo`; a
  failed/absent key keeps the fallback with the lock. The forwarded MAM payload
  is an XML element, so `_mam_rows` normalizes it to a `slixmpp.Message`
  (`_as_message_stanza`) before OMEMO detection and `message_markup`; without
  that normalization the element has no `.xml` and the row looks unencrypted.
  The server `<delay/>` is read from the outer MAM result first
  (`_message_timestamp`): a normalized message answers the unregistered `delay`
  interface with an empty placeholder, so checking it first would hide the real
  timestamp. A plaintext copy arriving
  after an already stored fallback (live after MAM, or a later MAM page)
  upgrades that row in place; a real plaintext row is never overwritten. MUC
  OMEMO history remains fallback until occupant/real-JID context is available.
- UI: the Privacy preferences tabs («Общие» + «OMEMO» — the latter with the
  blind-trust option + info glyph, the alias-sync toggle, the own fingerprint
  with compact copy/QR icon buttons and a device-manager button), the device
  manager (`ui/omemo_devices_dialog.py`, per-row icon actions for
  trust/rename/copy/delete; the current device keeps a disabled delete button
  so all action columns align; only global Refresh/Close at the bottom), the
  chat lock/shield buttons with the reaction-style `ui/omemo_popup.py`, and the
  roster «Управление OMEMO» entry (a shield icon, in the rename/group/
  subscription block). The lock button is shown whenever OMEMO is available —
  only the «OMEMO» mode entry is gated on the peer's support, which is
  determined by the peer's caps **or** by a non-empty device list (many clients
  publish devices without advertising OMEMO in disco). The QR code is rendered
  by a bundled pure-Python encoder (`xmpp/omemo/qr.py`); `ui/qr_dialog.py`
  caches the matrix in a resizable `QrCodeView` (280 px default) and repaints
  it at the current window size without re-encoding.
- On the chat toolbar the lock and shield sit **after** the XEP-0224 attention
  bell (so the shield appearing/disappearing only moves the trailing stretch),
  and the lock's mode menu entries are checkable (the active mode carries the
  tick). The device manager and the shield popup render each device's trust as a
  **coloured shield icon** — `shield-trusted.svg` (solid green, manually
  trusted), `shield-blindly.svg` (green outline, blindly trusted),
  `shield-unknown.svg` (yellow, undecided), `shield-distrusted.svg` (red,
  distrusted); a click toggles trusted↔distrusted and each manager **and popup**
  row also shows the device's `device_last_seen` with the name in **bold**.
  Devices are
  ordered by `OmemoManager.sorted_devices` — recent activity first, then named
  devices (alias/peer label/learned), then the rest. The shield popup sizes to
  its content and grows **upward** from the click point (a small gap keeps the
  button uncovered), falling back below when there is no room above; it only
  scrolls once the list exceeds ~10 rows or neither side fits, and carries a
  header button (`gtk-preferences.png`) to the full manager. The popup is
  parented to the chat window (`MainWindow._chat_dialog_parent()`) so that
  manager also opens over the chat, and its height is summed from the row
  widgets (the scroll area's size hint is 0 until the event loop runs).
- A new/untrusted device warning is a chat status line naming the device id, its
  JID and a **short** fingerprint (first three groups + `…`) with a
  `stanza:omemo:<jid>` control link to the device manager (relayed in-page like
  every `stanza:` link); an own device (`device.bare_jid` == our JID) gets a
  distinct text. `aesgcm://` URLs are linkified (`include/utils._URL_RE`) so the
  media preview embeds OMEMO-encrypted images/audio/video; the preview
  service decrypts them (`MediaPreviewService._download_aesgcm`, used by the
  viewer and audio playback too), and a file sent from an OMEMO chat over
  HTTP Upload is encrypted the same way (`JabberClient.send_omemo_file`: the
  ciphertext is uploaded and the `aesgcm://…#iv+key` URL travels inside the
  OMEMO message; 1:1 only — a room or a non-OMEMO chat uploads it plainly,
  and P2P transfers are not covered). The sender's local echo reuses the real
  OMEMO stanza id/media stashed in `_upload_results`, so the MAM fallback copy
  (which the sending device cannot decrypt) deduplicates instead of adding a
  second "This message is OMEMO encrypted." row.
- An incoming encrypted message automatically switches its chat to OMEMO mode
  (so the reply is encrypted too) when `omemo.auto_enable` is on (default),
  with an «OMEMO enabled.» status line.
- Opening the device manager or the shield popup force-downloads the contact's
  device lists (`refresh_device_lists(..., force=True)`), so devices show up
  even when no PEP push has arrived. Our own device gets a readable label from
  the resource at login when it has none (`ensure_own_label`). A contact's
  device name (`OmemoManager.device_name`) is resolved as **user alias → peer
  label (omemo:2 signed label) → learned client name → raw resource →
  `Device <id>`**: the learned name comes from the resource that last sent a
  **decrypted 1:1** message (persisted in `omemo.json` under `device_names`),
  resolved through XEP-0092 `<name>` or XEP-0115 caps
  (`JabberClient.resource_client_name`). The device's `device_last_seen` is set
  when a message from it is decrypted and refreshed from presence for devices
  already mapped to a resource (throttled to one write per minute).
- Deleting an own device (`OmemoManager.purge_device`) downloads the published
  device list per namespace, removes the device and re-uploads the result
  (preserving the remaining devices' signed labels), then syncs the offline
  cache. `SessionManager.update_device_list` only processes *incoming* PEP
  updates and never publishes, so the download/pop/upload sequence (as in the
  library's own `purge_backend`) is required. The current device is refused
  (both in the manager and the dialog), and a device absent from both
  namespaces raises a visible error instead of reporting success.
  `OmemoManager.devices()` filters
  out devices that are inactive in every namespace, so a removed device — own or
  a peer's — no longer appears in the manager or popup even though the offline
  cache keeps it.
- Device names/aliases can be mirrored to a private PEP node
  (`core/omemo_aliases.py`, `urn:xmpp:omemo:aliases:0`, access model
  `whitelist`, default-on `omemo.alias_sync`): a manual rename is published
  (overwriting), a learned name only fills a node gap (never overwrites). A
  publish is the union of local aliases, the node's current names (preserved)
  and learned names, and the node snapshot is fetched before the first publish
  so another client's names are not wiped. Fetched names merge into the local
  aliases (local wins). A failed fetch leaves the node state unknown (never an
  empty overwrite), an absent node is seeded from the local aliases, and a
  cleared alias drops its server-snapshot entry so it cannot be resurrected.
  Publishing goes through `core/private_pep.py` (raw IQ + XML
  `publish-options`; slixmpp's dict form is not used). The account's resources
  subscribe to the node (`_subscribe_own_pep`); a live
  `omemo_aliases_updated` event replaces the local alias set (server wins) and
  refreshes open device dialogs.
  [`tests/test_omemo.py`, `tests/test_omemo_crypto.py`]

### 14.4.2 CAPTCHA Forms (XEP-0158 / XEP-0221 / XEP-0231)

- A field's `<media xmlns='urn:xmpp:media-element'/>` is parsed from its raw
  XML (no XEP-0221 plugin needed). A `cid:` media URI is resolved from a sibling
  `<data xmlns='urn:xmpp:bob'/>` payload (XEP-0231) into an inline `data:` URI
  by `_bob_data_uris`/`_resolve_bob_media` (`get_registration_form` and
  `_captcha_form`); `DataFormWidget._load_media_image` decodes `data:` URIs
  without a network fetch, so ejabberd's embedded captcha images show inline. A
  challenge arrives as a `<message>` with
  `<captcha xmlns='urn:xmpp:captcha'><x type='form'/>` (handled by its own
  `MatchXPath`; the guard in `_on_message` keeps it out of the chat) or inside a
  CAPTCHA-protected room's join error presence. Both emit
  `captcha_challenge(jid, form, oob, body)`.
- `MainWindow._on_captcha_challenge` opens a non-modal `CaptchaDialog`; the
  `DataFormWidget` renders the challenge: an image URI is fetched in a worker
  thread and shown inline, audio/video URIs open in the media viewer, and a
  `SHA-256` hashcash field is solved in the background (`sha256(answer)`'s least
  significant bits match the field label, prefixed with the `from` JID).
- Answering calls `client.answer_captcha`, which sends
  `<iq type='set'><captcha><x type='submit'>…` (FORM_TYPE, challenge, sid and the
  answers copied verbatim); a room that rejected the join is re-joined
  afterwards. The registration dialog renders an embedded CAPTCHA form the same
  way and shows the query-level `<instructions>`/OOB URL. The media viewer zooms
  images with Ctrl+wheel (0.1–8×, Ctrl+0/double-click resets to fit) and pans a
  zoomed image by dragging it with the left mouse button. Fit (`_zoom = 1.0`)
  only downscales images larger than the viewport; an image smaller than the
  viewport keeps its original pixel size (no upscale on open, resize or
  fullscreen), so zoom factors are relative to that downscale-only baseline.
- An inline `<video>` preview (class on the `.stanza-media-video` wrapper span)
  toggles play/pause on a single click (a 250 ms timer that the double-click
  handler cancels) and opens the fullscreen viewer on a double click; the video
  viewer window keeps native `controls`, a single click
  toggles play/pause (a 250 ms timer the double click cancels), and its
  double-click asks Python through a QWebChannel `bridge.toggle_fullscreen()`
  (`stanza:viewer-fs` navigation matched by whole URL is the fallback).

### 14.5 HTTP File Upload (XEP-0363)

- A toolbar above the input offers flat icon buttons: Clear chat, History
  (`history.png`, opens the history manager for this JID — 1:1, MUC and private
  tabs alike — via `ChatWidget.history_requested`), vCard, Smiley
  (`smiley.svg`, opens `ui/smiley_picker.py` — a frameless `Qt.Popup` grid of
  the current emoticon set whose chosen code is inserted as plain text into the
  input; source-agnostic `SmileySource`/`EmoticonSetSource`), and
  Send file (a menu with "P2P" and "HTTP Upload" for 1:1 chats; in a conference
  a plain button, HTTP Upload only). The Send control is a vertical icon-only
  button (an Enter-style arrow) whose height tracks the input field. The input
  is vertically resizable via a thin drag handle on
  its top edge, just below the toolbar (dragging up grows the field, down
  shrinks it; height persisted in `chat.input_height`), and files may be
  dropped anywhere over the chat view or input; the view and the input disable
  `acceptDrops`, and `ChatWidget` installs a recursive drop filter on the view
  plus its internal WebEngine/QML child widgets (including late children), so
  drops reach the widget and are forwarded (multi-file) as
  `files_upload_requested(jid, [paths], method)`.
- Dropping or picking files opens the non-modal `FileTransferDialog`: one row
  per file — image thumbnail (or a generic file icon), name + size, and a
  per-file `QProgressBar` — plus one shared caption field and OK/Cancel. Before
  OK a row is pending and its cancel button («Убрать из очереди») removes that
  file from the queue; OK starts only the files still pending. Closing the
  dialog keeps the pending queue; an active transfer keeps its own cancel
  action. OK starts the transfers while the dialog stays open and shows live
  progress. A new send always inserts a new card; «Очистить завершённые»
  removes all finished cards, and the window auto-fits a few cards before it
  starts scrolling. Each
  row also shows live stats — transferred / total, the current speed (EMA over
  samples ≥ 0.3 s, `format_speed`) and an ETA (`format_eta`) — and the average
  speed on completion; the numbers are derived from the integer progress
  percentage and the file size, so no extra protocol data is needed.
- `core/client.py` implements the protocol:
  `upload_http(jid, path, caption="")` → discover the service (`urn:xmpp:http:upload:0`
  via disco items/info, cached) → request a `<slot>` (filename/size/
  content-type) → PUT the bytes streamed in 64 KiB chunks (`http.client`,
  Content-Length + `conn.send`, progress fraction shared via
  `_UploadProgress`) → send the `get` URL as a 1:1 or MUC message. Progress
  is reported through `file_upload_progress(jid, start|progress|done|error,
  detail, path)`, updating the dialog bars and chat status lines. The dialog
  is parented to the issuing window (chat or roster) and centered over it
  (`_place_dialog_over`). The shared caption becomes the XEP-0066 `<desc/>` of
  every file in the batch; no separate caption message is sent. A clipboard
  image opens the separate `ui/image_send_dialog.py` (large preview that
  re-scales with the window, one caption, progress, automatic close on success).
  The image dialog owns its start/error progress UI, so a Ctrl+V upload leaves
  no permanent `ft_upload_started` status line in the chat. For 1:1 uploads the `get`
  URL and its caption are rendered as a real outgoing media message via
  `_display_local_outgoing` with the **sent** stanza id and the media dict
  (`JabberClient.take_upload_result`), so an XEP-0184 receipt matches the local
  row and the media card renders like every other media message (the sending
  resource never sees its own carbons echo); in MUC the room echo renders it.
- "P2P" routes to the Jingle file transfer (§14.5.1); the roster context menu
  also gains "Send file → P2P / P2P IBB / HTTP Upload" for contacts (and
  conferences).
- When the HTTP Upload slot request is rejected for the file being too large
  (`file-too-large`, or a `not-acceptable` / `resource-constraint` error),
  `_http_upload_flow` emits `http_upload_oversize(jid, path)` instead of an
  error; `MainWindow` retries that file over P2P with the SOCKS5 method.

See `XEPs.md` for the full supported-extensions matrix and `CHECKLIST.md` for
the XEP-0479 (Compliance Suites 2023) Client / Advanced Client checklist.
XEP-0453 (DOAP usage in XMPP) is implemented as the root `doap.xml`: a
generated RDF/XML `Project` with the homepage/repository/license/platform, the
RFCs and one `xmpp:SupportedXep` per XEP listed in `XEPs.md` (status `complete`,
except XEP-0096 `wontfix`). `tools/build_doap.py` regenerates it and
`tests/test_spec_sync.py` fails when the file drifts from the table.

### 14.5.1 Jingle P2P File Transfer (XEP-0234/0260/0261, `xmpp/jingle.py`)

- slixmpp has no Jingle core plugin, so `JingleFileTransferManager`
  (`client.file_transfer`) implements the XEP-0166 signalling directly on the
  slixmpp stanza objects. It is driven by IQ handlers registered with
  `MatchXPath("{jabber:client}iq/…")` for `{urn:xmpp:jingle:1}jingle` and the
  XEP-0047 `{http://jabber.org/protocol/ibb}open|close|data` elements.
- **Sending**: `client.send_file_p2p(jid, path, method, target="", caption="")`
  serializes sessions with a lock. A XEP-0234 `<description><file/>` carries
  name, size, media-type, date, the optional caption in `<desc/>` and a SHA-1
  `<hash/>` (`urn:xmpp:hashes:2`).
  - **Multiple resources (XEP-0353)**: when no explicit target is chosen and
    more than one online resource exists, a private `<propose>` with the file
    description is sent to every JMI-capable resource; the first `<proceed>`
    selects the full JID for `session-initiate`, the other proposals are
    retracted, and a timeout falls back to the best remaining resource.
    `FileTransferDialog` offers «Все клиенты» (default) or one concrete client
    (`JingleFileTransferManager.targets`); a chosen full JID is used directly.
  - An incoming proposal is surfaced as `file_offer`; accepting sends
    `<proceed>` and the following `session-initiate` is auto-accepted with the
    selected save path. A `<retract>`/`<reject>` emits
    `file_offer_cancelled` and closes the prompt.
  - `method="p2p"`: XEP-0260 SOCKS5 first. The candidate list always includes
    our `direct` listener candidates (`xmpp/bytestream.py`,
    `listen_for_bytestream`, priority 126<<16) and, when a file proxy is
    discovered/configured, a `proxy` candidate (priority 10<<16). The initiator
    dials the peer's candidates in priority order with
    `connect_bytestream` (`DST.ADDR = SHA1(SID + initiator + responder)`, port
    0), sends `candidate-used`, activates a nominated proxy candidate
    (`<activate/>` + `<activated/>`) and streams the file. On failure it sends
    `transport-replace` with the IBB transport, the peer answers
    `transport-accept`, and the file continues over IBB.
  - `method="p2p-ibb"`: XEP-0261 In-Band Bytestreams immediately — Jingle
    session negotiation, then XEP-0047 `<open/>`, base64 `<data seq sid/>`
    chunks of `block-size` bytes (seq wraps at 65536) and `<close/>`. IBB uses
    **4 KiB blocks sent one at a time**; this matches ejabberd's default c2s
    shaper (3000 B/s, 30000 B burst): a 4 KiB block is ~5.5 KiB on the wire
    (~1.8 s) while 32 KiB is ~44 KiB (~14.6 s), and a pipelined window only
    queues blocks until the 60 s IQ timeout fires. Progress is therefore
    acknowledged block by block; total time is still bounded by the shaper
    (a 39 MB file is ~4 h 51 min). A peer rejecting the `<open/>` block-size
    falls back to 4 KiB. Data IQs use a 60 s timeout and a timed-out block is
    retried once with the same `seq` only while the stream is connected; a
    `ConnectionReset` aborts instead of replaying the seq after resumption. The
    receiver ignores duplicate `seq` values and fails (and removes the partial
    file) on a real gap. Jingle `session-accept` waits up to 120 s.
- **Receiving**: `file_offer(offer_id, from, meta)` is emitted for an incoming
  `session-initiate`. With `files.auto_accept` on, `MainWindow` answers
  immediately saving into `files.download_dir` (unique name); otherwise it
  shows `IncomingFileDialog` (confirm, then `QFileDialog.getSaveFileName`) and
  calls `client.answer_file_offer`. Accepted files are saved, acknowledged with
  a XEP-0234 `session-info <received/>` and the session is terminated. Remote
  file names are sanitized (`include/utils.safe_filename`) to prevent path
  traversal (XEP-0234 §12).
- **Progress**: `file_transfer_progress(jid, start|progress|done|error|cancelled,
  detail, path, out|in)` updates the shared `FileTransferDialog` rows for sends
  and receives; `progress` carries the number of acknowledged bytes.
  `file_transfer_status` reports the S5B→IBB fallback. The dialog is
  a reusable list of vertical file cards (name row with the cancel button at
  the right, full-width progress bar, bytes/speed/ETA/status/encryption);
  every send inserts a new card at the top
  (a repeated path is never silently reused), and «Очистить завершённые»
  removes all done/failed/cancelled cards while active transfers stay. The
  dialog auto-fits a few cards and scrolls only when they exceed the screen;
  the encryption lock aligns with the progress bar's right edge. An incoming
  `file_offer` creates a waiting card **and shows/raises the dialog** before
  the session is accepted; the send button is disabled while the window is
  incoming-only. Errors are shown as short status text
  (`ft_error_timeout`/`ft_error_connection`/`ft_error_server`/
  `ft_error_not_accepted`/`ft_error_out_of_order`); the full exception stays
  in the log and never becomes the progress-bar label. The bar has 0.1 %
  resolution and speed uses a ~5 s window, so an IBB transfer updates every
  block (~1.8 s) rather than once per percent. A local cancel sets
  `JingleSession.cancelled`, stops the IBB/S5B loop after the current block and
  sends `session-terminate/cancel`; an incoming `session-terminate` is emitted
  as `cancelled` with the correct direction, and late progress does not revive
  a finished card. Receiving shows the OSD via `_notify_osd_file` when
  `files.download_notifications` is on.
- Features `urn:xmpp:jingle:1`, `urn:xmpp:jingle:apps:file-transfer:5`,
  `urn:xmpp:jingle:transports:s5b:1` and `urn:xmpp:jingle:transports:ibb:1` are
  advertised in disco (`core/client.py`).

### 14.5.2 Media Sharing & Hashes (XEP-0385/0372/0300/0428/0066/0333)

- Incoming media messages are parsed by `core/client.message_media()` into a
  dict (`name`/`size`/`media_type`/`width`/`height`/`hashes`/`url`/
  `description`/`hide_body`): a XEP-0385 `<media-sharing>` block (optionally
  wrapped in a XEP-0372 `<reference type='data'>`), a bare data reference or a
  XEP-0066 `<x xmlns='jabber:x:oob'><url/><desc/></x>`, plus the XEP-0428
  fallback body range.
  It is passed as `media=` through the message events and stored in the
  history `media` JSON column. A differing OOB/body media URL is kept in
  `fallback_urls`; `MediaPreviewService._download_with_url` retries it only
  after the SIMS URL fails and rejects a fallback whose announced hash/size
  does not match, so a broken bridge source does not change normal SIMS
  behaviour. The successful candidate is persisted as `resolved_url` in the
  media-cache index and exposed by `resolved_url()`; legacy cached fallback
  entries without it are revalidated once. The primary remains the
  download/cache key, while copy/share/open-in-browser/display actions use the
  resolved URL (`MainWindow._canonical_media_url`/`_canonicalize_media_content`,
  `MediaViewer._display_url`, QML `resolvedUrl`, `media_for_url` matching all
  candidates). When a preview replaces the body link, QML
  `_body_without_media_url` and WebEngine `_media_body` strip every candidate
  (`media_candidate_urls`) via `strip_media_urls`, keeping captions and
  unrelated links. The viewer uses the same fallback resolver, and old history
  rows derive it from their body. `media_fallback_urls`/`media_items_for_body`
  keep same-file alternates attached to the primary item while treating distinct
  body image URLs as separate ordered items with URL spans; a single image URL
  in text renders as an inline thumbnail at the URL, multiple image URLs render
  numbered inline chips plus a gallery block underneath, and image-only
  messages render the gallery alone (single image keeps the preview card).
  `stanza:gallery:<ref>/<index>` opens `MediaViewer` on that gallery index;
  the viewer adds Left/Right (and `‹`/`›`) navigation via window-level
  shortcuts (focus set to the image area on show), an `i / N` counter,
  disabled edge arrows, zoom/pan reset on switch, neighbour preload, and
  Save/Copy/Share of the current resolved URL. QML exposes `mediaGallery`/inline
  body HTML and updates the inline thumbnail in place (both `bodyHtml` and the
  QML-rendered `displayHtml`); gallery cells use their
  explicit `Repeater.index` (not the outer message row index), visible-row
  requests fetch `mediaItems` even when the primary thumbnail is cached, and a
  failed gallery thumbnail falls back to a placeholder; audio/video stay outside
  the image gallery. With `chat.media_preview=none` all URLs remain plain links.
- Rendering (`ChatThemeFactory.render_message(media=…)`): the fallback body
  range is stripped and a file card (name, size) plus the preview (classified
  by the announced media-type when the URL has no useful extension) is shown.
  Image previews carry inline `max-width`/`max-height` bounds from
  `media_preview_size`, including cached and loading placeholders; a ready
  preview has no forced `width` and uses `width:auto;height:auto`, so a cached
  thumbnail keeps its aspect ratio and an older/larger one cannot render at
  natural/full-screen size. Settings apply live; QML rows request previews
  only for visible rows (`markup(..., fetch=False)` is side-effect free), and
  preview downloads/decoding are bounded to two active jobs with a scaled
  `QImageReader` decode (40 MP source cap) so a media-heavy history cannot
  allocate hundreds of full-size image buffers at once. QML rows keep only the
  cached `thumbnailFile` and omit the duplicate base64 `thumbnail` value; the
  debug file log redacts large base64 image payloads as well as vCard BINVAL.
  Local image uploads also record width/height from the file header in their
  SIMS metadata and QML rows use those or the preview thumbnail header for the
  aspect-correct preview box.
- Sending (`JabberClient._attach_media_sharing`, from `_http_upload_flow`)
  builds the same block with XEP-0300 sha-256 + sha-1 hashes, the OOB URL,
  optional OOB/SIMS `<desc>` and the two fallback ranges; a batch caption is
  copied to every file and no separate caption message is sent. The features
  `urn:xmpp:sims:1`,
  `urn:xmpp:reference:0`, `urn:xmpp:hashes:2`, `jabber:x:oob`,
  `urn:xmpp:fallback:0` and `urn:xmpp:chat-markers:0` are advertised in disco.
- **Encryption (XEP-0391/0396, `xmpp/jet.py`)**: when `files.encryption`
  allows it and the peer advertises `urn:xmpp:jingle:jet:0` +
  `urn:xmpp:jingle:jet-omemo:0`, the content carries
  `<security xmlns='urn:xmpp:jingle:jet:0'
  cipher='urn:xmpp:ciphers:aes-128-gcm-nopadding'
  type='eu.siacs.conversations.axolotl'><encrypted …/></security>` — a legacy
  OMEMO KeyTransportMessage (per-device `<key/>` plus `<iv/>`, no payload)
  whose key and IV protect the stream. The transfer is one AES-128-GCM stream
  with the 16-byte tag appended; the receiver decrypts with the equivalent CTR
  keystream and verifies the tag with GCM at the end, keeping the data in
  `<path>.part` until then. `require`/`strict` refuse to send without a key and
  answer `security-error` when an encrypted offer cannot be decrypted; `strict`
  also terminates a plain offer with `security-error`. Sizes and hashes
  describe the plaintext file.
- Verification (`files.verify_hashes`): the downloaded original is checked
  against the announced hashes (`include/media.verify_hash_details`); a
  mismatch adds a service line to the chat (`media_hash_mismatch`) and logs a
  warning with URL, file name/type, declared vs actual size, algorithm and
  expected/actual digests in both base64 and hex (media previews and the Jingle
  receiver). It never fires when no hash was announced. Service/status lines
  are kept across a QML re-render/resume in their chronological stream
  positions (`_render_stream` merges them with the messages for QML and
  WebEngine/fallback), without duplicating them or collecting them at the
  bottom.
- XEP-0333: outgoing chat/groupchat messages carry `<markable/>`; an incoming
  bodyless `<displayed id='…'/>` (own `MatchXPath` handler) marks the message
  read with a session-only eye (XEP-0184 delivery keeps the separate `✓`).
  `MainWindow._on_chat_marker_displayed` resolves a 1:1 bare JID, a MUC
  `room/nick` to the room (or an open private-message key), and `ChatWidget.
  mark_message_read` stores the viewer list on the outgoing row. Delivery and
  read state live in session maps keyed by every message id, so they survive a
  tab resume/re-render or history reload. Both marks share a `.receipt-row` under
  the time (eye first, delivery check second, both inline); the MUC tooltip
  names at most ten viewers plus «и ещё N». The QML delegate renders the same
  outgoing-only row at the top-right of the first actual content block (text
  body, otherwise the image/video/audio preview), not inside
  `messageTimeBox`'s size, so the timestamp box stays fixed and receipt
  appearance never grows the header or moves the body. Media-only screenshots
  reserve the same right gutter through `_mediaBoxFor(..., receiptGutterWidth)`
  and the `InlineMedia` maxWidth, keeping the marks in the gutter beside the
  preview rather than over the preview or timestamp, with the eye left of the
  delivery check, tooltips from `readTitle` and `deliveredLabel`, both glyphs
  vertically centred in a shared `receiptGlyphHeight` cell (the emoji eye and
  time-font check have different line metrics), and time selection covering
  only the timestamp text. Outgoing bodies and media reserve
  a fixed right gutter (`receiptGutterWidth` from hidden glyph probes;
  `bodyText`, `bodyEditLoader`, `bodySelect` respect it) so marks never reflow
  text or resize previews; incoming bodies and media keep full width.
  `QmlChatView` resolves receipt updates by any stable message id and updates
  the source/model row in place. No SQLite schema is changed.

### 14.5.3 Whiteboard (`ui/whiteboard_dialog.py`, `ui/whiteboard_canvas.py`)

- Phase 1 (local): the chat/конференция toolbar button `whiteboard.svg`
  (`ChatWidget.whiteboard_requested` → `ChatWindow` → `MainWindow.
  _on_whiteboard_requested`, a singleton dialog per conversation; also reachable
  from the roster contact/conference context menu's «Открыть доску» right after
  the «Звонок» submenu) opens `WhiteboardDialog` — an icon-only tool palette over
  a custom `QPainter` canvas (`WhiteboardCanvas`).
- Tools (grouped by `QFrame` separators): the manipulation tools (select /
  move / rotate / scale and «Удалить», an object operation) then, after a
  separator, the drawing tools (pencil / line / **arrow** / rectangle / ellipse
  / rhombus
  / polygon, a **bucket** «Заливка» that fills — or on a second click unfills —
  only the closed shape under the cursor, the empty background is never flooded,
  an **eraser** that removes the shape under the cursor on a click and while
  dragging, a **text** tool — a click opens a multiline input
  (`QInputDialog.getMultiLineText`) and the text becomes a vector glyph-outline
  path (`QPainterPath.addText` → `svg_path.path_to_d`) stored as a plain
  `<path d="…"/>`, and an **insert-image** button (`wb-image.svg`) that reads a
  PNG/JPEG/GIF/BMP/WebP file and places an `<image>` shape at the view centre —
  in a shared session whose peer advertises `urn:xmpp:http:upload:0` the image is
  uploaded (`client.upload_http_media`, XEP-0363) and referenced by URL, else
  embedded as a `data:` URI (`image_data_uri`, a 2 MB/format limit; a failed
  upload falls back to the embedded form); an uploaded URL is fetched off the UI
  thread by `WhiteboardCanvas._ImageFetcher` (bounded, cached, our own bytes
  seeded); then the line width (a menu whose actions are checkable, the active
  width ticked), line colour, fill colour and a «Заливка» toggle (whether newly
  drawn closed shapes are filled; off → `fill=""` → `fill="none"`); a
  **stacking-order** menu (`wb-order.svg`, next to undo/redo) with
  front/forward/backward/back → `WhiteboardManager.reorder` (renumbers the
  drawable siblings' `primary-weight`; a local board reorders the canvas list)
  and a **group/ungroup** pair (`wb-group.svg`/`wb-ungroup.svg`, enabled when 2+
  shapes / a grouped shape are selected — Ctrl+click adds to the selection) →
  `WhiteboardManager.group_shapes` (a `<g/>` + reparenting) / `ungroup`
  (composes the group's `transform` into the children via
  `include/svg_transform.py`, reparents them back, removes the group); a grouped
  shape is selected as a whole (outlined in green, `_group_world_bbox`) and its
  drag moves the group's `transform` (`set_group_transform`); a local board
  groups the canvas list directly;
  then the board operations «Очистить» (drawable children only, metadata
  preserved), «Сохранить как SVG», «Сохранить как PNG», «Размер холста»
  (`wb-resize.svg` → a preset picker (`_canvas_size_items`, 600×400 … 1920×1080,
  the current size preselected) → `WhiteboardManager.set_view_box`, the `viewBox`
  op) and
  «Поделиться снимком» (a temp PNG → the `ShareDialog` with the source
  conversation preselected → only on «Отправить» `JabberClient.upload_http_media`
  (HTTP Upload/XEP-0363), which returns the full XEP-0385 media dict → the link
  is sent **with SIMS metadata** to the chosen targets; cancelling removes the
  temp file); then
  «Поделиться доской» and «Завершить сеанс». The «Заливка» toggle has its own
  bucket-plus-check icon (`wb-fill-toggle.svg`). An arrow is one path — a shaft
  plus an open (V) head (`WhiteboardCanvas._arrow_d`) — so it renders identically
  locally and remotely.
- The document is a list of shape records (`id`, `rid`, `kind` — `path` or
  `image` — geometry, `stroke`, `stroke-width`, `fill`, `fill-opacity`,
  `stroke-linecap`, `stroke-linejoin`, `fill-rule`, `QTransform`); a fill with
  `fill-opacity="0"` (Psi+ sends a transparent fill for an outline) is rendered
  and exported as no fill. The cap/join/fill-rule are read (an absent attribute
  uses the SVG default `butt`/`miter`/`nonzero`) and our own shapes carry
  `round`/`round`/`evenodd` in `shape_attrs`/`to_svg`, so peers render them as
  we do;
  On receive the basic SVG shapes a peer may use instead of a `<path/>`
  (`rect`, `ellipse`, `circle`, `line`, `polyline`, `polygon` — Psi sends them)
  are converted to path data (`include/svg_shapes.element_d`), so they render,
  select and export like any path; an unsupported element is logged, not
  silently dropped.
  `to_svg()`/`save_svg()` and `render_image()`/`save_png()` serialise it (the SVG
  viewBox and the PNG are the board size from `include.constants.
  WHITEBOARD_WIDTH/HEIGHT`, overridable by the shared document's `viewBox` via
  `set_view_box`; the PNG is a shapes-only render on white). A vector shape is
  exported as a `<path d="…"/>` (`include/svg_path.py` builds the `d` strings;
  the canvas parses `d` back for remote shapes via `svg_path.parse_path`), an
  image as `<image x/y/width/height/xlink:href="…"/>` (a `data:` URI is decoded
  inline; an uploaded `http(s)` URL is fetched off the UI thread, bounded and
  cached).
- In the **select** tool a click selects a shape and draws rotate/resize handles
  plus a **move** marker below the box (`wb-move.svg`, constant screen size,
  hit-tested in widget coordinates) so even a tiny shape is easy to drag;
  dragging the shape body or the move marker moves it and the handles
  rotate/scale it about the bounding-box centre (the move/rotate/scale tools
  remain as an alternative). `Delete` /
  `Backspace` removes the selection. `Ctrl+wheel` zooms the view anchored at the
  cursor (0.25–8×), `Ctrl+0` and a double click on empty space reset it, and the
  view pans by dragging empty space in the select tool or by dragging with the
  middle mouse button in any tool — the view transform is local and never part
  of the document or the session. `Esc` only clears the selection (it never closes the
  board); closing the window hides it (the board and its session live in
  `MainWindow._whiteboards`), and «Завершить сеанс» (confirm → end session →
  clear → hide) or logout (`_reset_account_ui`) discards it.
- Phase 2 (collaborative): `xmpp/whiteboard.py::WhiteboardManager` (created as
  `client.whiteboard`) owns the sessions. A session is a Jingle application
  type `urn:xmpp:jingle:apps:svg-whiteboard:0` over the SXE transport
  (`urn:xmpp:jingle:transports:sxe`, `<host/>`); the shared document is a
  `xmpp/sxe.py::SxeDocument` (XEP-0284 record model). For a 1:1 session the
  initiator is the host (`session-initiate` → `session-accept`); for a MUC
  session the room JID is the host and the payloads travel as `groupchat`
  messages. The document root uses a **fixed default record id**
  (`whiteboard.WHITEBOARD_ROOT_RID`, `"0"`), so an incremental
  `<new parent="…"/>` refers to a record every peer already has; a foreign
  host's root RID is **adopted** from the snapshot (`SxeDocument._adopt_root`,
  XEP-0284 §10.3, re-parenting the local top-level records). The canvas
  `viewBox` is read from the document (`WhiteboardManager.view_box` →
  `WhiteboardCanvas.set_view_box`), the host's being authoritative;
  `document-begin`'s `prolog` carries the XML prolog plus the SVG DOCTYPE
  (`whiteboard.DOC_PROLOG`); the client advertises the `collaboration`/`sxe`
  disco identity; a refused invite (`WhiteboardManager.refuse_session`) is a
  `session-terminate` with the `<unsupported-applications/>` reason. A MUC session
  id is **derived from the room JID** (`WhiteboardManager._muc_sid`) so all
  participants converge on one shared document, and `start_session` reuses an
  existing room session. The SXE messages are `connect` (host answers with a
  `state-offer`), `state-offer`/`accept-state`/`refuse-state` and `state`
  (`document-begin` → `new`/`set`/`remove` → `document-end`); a `document-begin`
  snapshot is **merged** (`_apply_state` adopts the root RID and unions the
  drawable records) so a late joiner gains the existing shapes without the
  active peers losing theirs. The session lifecycle is a chat status line
  («Начата сессия рисования» / «Сессия рисования завершена») gated by
  `chat.whiteboard_show_status`: the manager emits `whiteboard_activity(peer,
  active)` once per span (`_active_peers`); a MUC `end_session` **broadcasts a
  `<close/>`** (client extension) when **we** leave — the receiver keeps the
  session and the document and only drops that participant from
  `session.participants`, so the board continues for everyone else. Our own
  leave starts a 60 s grace during which the room's SXE is ignored (no
  immediate re-invite; an explicit share/join clears it, and a later declined
  invitation is remembered). A passive occupant / late room joiner learns of a
  board from any incoming SXE or the presence `<sxe>` advertisement
  (`JabberClient._on_sxe_presence` → `handle_sxe_presence`); the state snapshot
  comes from the host, so a late joiner after the host left may not get one. **Undo/redo** (buttons after «Удалить», `Ctrl+Z` /
  `Ctrl+Shift+Z`) is a shared history: every operation — own
  (`add_shape`/`update_shape`/`remove_shape`) or remote (`_apply_state`
  incremental edits; a join snapshot is not recorded) — pushes a patch of
  forward + inverse `<new>`/`<set>`/`<remove>` edits onto a per-session stack
  (`WhiteboardManager._undo`/`_redo`, capped at 100); `undo`/`redo` apply the
  inverse/forward, broadcast it and emit `whiteboard_state`, so the last
  move/rotate/scale/fill/add/delete is reverted for everyone; a new operation
  clears the redo stack. A **local (unshared)** board has its own undo/redo in
  `WhiteboardCanvas` (`_undo_stack`/`_redo_stack`, snapshots of the shapes +
  group transforms via `push_history`, capped at 50; the dialog routes to it
  when there is no session and clears it on attach/detach), so the buttons work
  on a plain board too; a drag pushes one snapshot (`_push_transform_history`).
  Bodyless `<sxe>`
  messages are routed by a dedicated `MatchXPath` handler
  (`JabberClient._on_sxe_stanza`), Jingle IQs by `_dispatch_jingle_iq`
  (`whiteboard.is_whiteboard_jingle` / a known sid), and the features are
  advertised in disco. A 1:1 `session-initiate` is addressed to the peer's
  **best full JID** (`WhiteboardManager._best_full_jid`: a resource advertising
  the whiteboard/SXE caps first, else the best available resource) — a bare-JID
  Jingle IQ is rejected by the server (`service-unavailable`); with no known
  resource the share fails fast and `whiteboard_failed(sid, "unavailable")` is
  emitted, and `MainWindow._on_whiteboard_share` warns (without blocking) when
  the peer's caps do not announce the feature.
  `_dispatch_jingle_iq` ignores `type='error'` IQs (an error echoes the original
  `<jingle action>`; routing it as an action caused a bogus invite and a phantom
  `session-accept`) but routes an error for a known session to
  `WhiteboardManager.handle_error` → `whiteboard_failed(sid, condition)`, and
  `WhiteboardManager.dispatch` only acts on `type='set'`. Sharing a board in a
  chat whose JID is our **own** (`start_session`) is kept local-only — no invite
  is ever sent to ourselves. When the peer advertises `urn:xmpp:jingle-message:0`
  the share is announced with XEP-0353 propose/proceed before the
  `session-initiate` (the shared `xmpp/jmi.py` helper; `_propose_and_initiate`
  waits up to 30 s for a proceed, a reject/retract emits
  `whiteboard_failed(sid, "rejected")`); `JabberClient._on_jingle_message_stanza`
  routes a whiteboard proposal by its `<description/>` namespace (or a response
  by `WhiteboardManager.owns_jmi(sid)`), surfacing `whiteboard_proposed` and
  answering via `client.answer_proposal(..., kind="whiteboard")` (a proceed makes
  the following `session-initiate` auto-join).
- The dialog's «Поделиться» button starts a session (`share_requested` →
  `MainWindow._on_whiteboard_share` → `WhiteboardManager.start_session`); local
  canvas edits (`shape_added`/`shape_updated`/`shape_removed`) become
  `add_shape`/`update_shape`/`remove_shape` SXE edits, and remote state
  (`whiteboard_state`) rebuilds the canvas (`WhiteboardCanvas.load_shapes`).
  An incoming `session-initiate` (`whiteboard_invite`) asks the user to join; an
  accepted invitation reaches the session through the XEP-0353 propose/proceed
  path and `MainWindow._on_whiteboard_ready` opens the board. A conference board
  started by another occupant is offered rather than joined (one prompt per
  session; declining keeps the session and refuses its state), and the dialog
  is a top-level window so the toolbar/roster can join the running board later.
  A toggleable participant sidebar (hidden by default, never persisted, sharing
  a `QSplitter` with the canvas so its width is adjustable) lists the senders
  recorded in `WhiteboardSession.participants` (`whiteboard_edit`) with their
  nicks/roster names and avatars, and highlights the last editor for two seconds
  with a palette-highlight row background (the key is matched by bare JID, so
  1:1 works too). An unchanged participant set refreshes only the highlight, and
  a plain `whiteboard_state` refresh keeps it.
- **Initial-state synchronization** follows XEP-0284: the `session-accept`
  echoes the host named in the offered `<transport><host/>` (§4.2) and sets
  `responder`; the joiner sends `<connect/>` only after the accept is
  acknowledged and retries it (2/5/10 s) until a `state-offer` arrives, since a
  host drops a request that comes before its payload channel is ready. Edits
  made before the snapshot are buffered and flushed once `<document-end>` has
  been applied (a host ignores edits from an unsynchronized peer).
- A board drawn locally is not lost when it is shared: the dialog's local
  shapes (no document record id yet) and its canvas size seed the new session
  (`start_session(shapes=…, view_box=…)`), and joining a peer's board merges
  them (`seed_local_shapes`, sent after the snapshot). Ending the session turns
  the same drawing back into a local board; a merged snapshot adopts the host's
  root attributes, so its `viewBox` is authoritative.
- **Edit rights** follow the Jingle `senders` of the content: `none` (a board
  switched off) freezes it for both sides, the accept echoes the offered value
  and a `content-modify` updates it, making the open board read-only until
  editing is enabled again.
- **Not implemented (possible future work):** the extended profile's optional
  attachment transfer over Jingle File Transfer (XEP-0234, §12.3). Large images
  are handled by embedding a `data:` URI or uploading via HTTP File Upload
  (XEP-0363) and referencing the URL, so the shared document always carries a
  resolvable reference; a future version may send very large content out of band
  with XEP-0234 and reference the received bytes instead.

### 14.6 Connection Security & Transport

- **Resource / priority**: `resource_mode` (`hostname`/`manual`) and
  `priority_mode` (`status`/`manual`). Status priority map: online/chat 50,
  away 40, xa 30, dnd 0; the manual value (0..127) is sent on every presence.
- **Account SOCKS5** (`proxy_mode=none|socks5`): `xmpp/socks5.py` performs an
  RFC 1928 CONNECT; `JabberClient._install_socks_proxy` replaces
  `xmpp._attempt_connection` so the socket is opened through the proxy and
  handed to slixmpp (`loop.create_connection(sock=..., ssl=...)`).
- **TLS mode** `tls_mode`: `direct` ("Только TLS"), `prefer` (default),
  `normal`. `prefer` tries `_xmpps-client._tcp` records first and falls back to
  the normal connection. `direct` pre-resolves
  `core/discovery.resolve_client_srv()` and raises `TLSOnlyUnavailable`
  (`login_tls_only_unavailable`) when the record is missing.
- **STARTTLS mode** `starttls_mode`: `always` (default; refuses to connect
  without STARTTLS → `tls_required`/`login_tls_required`), `opportunistic`,
  `never`. `tls_flags()` maps both selectors to the slixmpp flags.
- **Certificate verification** `allow_invalid_cert` (default off): SSL context
  created by `build_ssl_context` with `CERT_REQUIRED`/hostname. Direct-TLS and
  STARTTLS failures are caught and emitted as `certificate_error`; the
  reconnect loop pauses and `CertificateErrorDialog` offers Cancel, a
  session-only exception, or a persisted profile exception. The Advanced page
  has the corresponding red checkbox; ignoring verification shows an unverified
  certificate and a warning.
- **Keep-alive** `keepalive` → `xmpp.whitespace_keepalive`, every 60 s
  (`JabberClient.KEEPALIVE_INTERVAL_S`), below common two-minute server idle
  timeouts.
- `connection_info()` (mode, TLS version/cipher, SASL, keep-alive, SM, CSI,
  actual SRV endpoint, and `cert` — the peer certificate: subject/issuer CN+O,
  validity with days left/expired, serial, DNS SANs, SHA-256 fingerprint,
  `verified`) feeds the preferences info icon; the separate «Сертификат» icon
  opens `ui/certificate_dialog.CertificateDialog` non-modally with the shared
  `certificate_lines()`.
- **Client identity / caps branding**: a named disco identity
  (`client`/`pc`, `name=APP_NAME`) is added and `xep_0115.caps_node` is set to
  the human-readable `Stanza IM <VERSION>` (slixmpp's defaults are a nameless
  `client/bot` and the `http://slixmpp.com/ver/…` node; clients that map caps
  nodes to names display the node verbatim for unknown clients). The XEP-0092
  `software_name`/`version`/`os` attributes are set explicitly because
  slixmpp's `plugin_init` only honours the `name` config key. The advertised
  version is `constants.VERSION_DISPLAY`: the plain `VERSION` outside a git
  checkout, with the short HEAD commit appended (`1.0.0 (<commit>)`) when running
  from one (`constants._git_commit`); it feeds the caps node, XEP-0092, the About
  dialog and the startup log. The disco identities/features are registered by
  `JabberClient._register_disco()`, re-run in `_on_session_start` before the
  first presence (then `xep_0115.update_caps`): a jid-less `add_feature`/
  `add_identity` is stored under the JID bound at call time, and the real
  resource is only assigned during the bind, so the `__init__` calls alone would
  be invisible to the post-bind disco. `_remove_default_disco_bot` removes
  slixmpp's fallback `client/bot` from the full/bare self nodes: plugin
  `session_bind` creates the full-JID node with features only, and an early
  local `get_info()` can make `_fix_default_info` mutate it with the default
  bot before our named identities are registered.

### 14.7 Stream Management & Client State (XEP-0198/0352)

- **Graceful shutdown**: `JabberClient.disconnect()` disables reconnect
  (`_reconnect_enabled = False`, `_shutting_down = True`, `_cancel_reconnect()`),
  sends `<presence type='unavailable'/>` and awaits
  `xmpp.disconnect(wait=1.0)` (slixmpp's future drains the send queue and closes
  the stream); `MainWindow._shutdown_async` waits for it before cancelling tasks
  and quitting, so the server ends the session immediately instead of holding it
  for the XEP-0198 resumption window (the account would otherwise stay online).
- `connection.stream_management` (default on) registers `xep_0198`: SM is
  enabled after bind and a dropped stream is resumed (`session_resumed`)
  without re-auth/roster/presence; unacked stanzas are replayed by `h` counter.
  `resume_expected()` (true only while `xep_0198.sm_id` is set) drives
  MainWindow's "Переподключение…". If the stream is not resumed within 10 s
  (`_RESUME_WINDOW_S`) or the server refuses (`sm_failed`), the client runs its
  own reconnect loop: `connect_async` retried with a 1/2/5/15/30 s backoff
  (capped, no attempt limit) until connected, emitting
  `reconnecting`/`reconnect_failed`/`reconnected`; a resume cancels it and
  `disconnect()`/logout stops it. `manual_reconnect()` backs the "Reconnect"
  button. MainWindow surfaces the state **above the status combo** (never in a
  window status bar): a thin `_conn_progress` bar and a flat `_reconnect_btn`
  whose text is the countdown «Переподключение N с» (`login_reconnect_countdown`,
  a 1 s `_reconnect_timer`) or «Переподключиться» (`_set_offline_status`); it is
  hidden once a session is live (`_clear_status`). The bar
  (`_ClickableProgressBar`) has a tooltip with the current state and a click
  toggles a wide inline panel (`_conn_panel`) with the stage +
  `connection_info_lines` (`_conn_state_summary`/`_update_conn_hint`).
- `connection.csi` (default on) registers `xep_0352`:
  `set_client_active()`/`_sync_csi()` send `<active/>`/`<inactive/>`.
  MainWindow recomputes activity from `QApplication.applicationState()` via an
  application event filter and the show/hide/toggle/Esc/close hooks, and
  re-sends the state on `session_start`/`session_resumed`/`csi_enabled`.
  The initial state is deferred for 1.5 s after `session_start` (the login
  presence/roster burst stays active), transitions are deduplicated, and an
  active transition probes subscribed contacts with no known resource
  (`JabberClient.probe_presence`) to avoid stale CSI-queued statuses. The
  preference is applied live by `JabberClient.set_csi_config()` (called from
  `_on_settings_applied`): it registers/unregisters the plugin and sends
  `<active/>` before disabling. Servers hold non-urgent chat states while the
  client is inactive, so `connection.csi_keep_active_for_typing_osd` (default
  off) forces active while `notifications.osd_typing` and `osd_enabled` are on
  (`MainWindow._keep_csi_active_for_typing_osd`). The option carries an info
  glyph (`info.svg`, blue «i»; `PreferencesDialog._info_icon`) whose tooltip
  explains the server-side chat-state buffering; the same glyph is used for the
  connection/certificate/STUN information affordances.

### 14.8 Service Discovery — File Proxy & STUN/TURN (`core/discovery.py`)

- **XEP-0065**: `discover_file_proxy()` uses `xep_0065.discover_proxies()`
  (server `disco#items` + `category='proxy' type='bytestreams'`); JID keys are
  sorted with `key=str`.
- **STUN/TURN**: `discover_stun_turn()` queries SRV
  `_turns/_stuns/_turn/_stun._tcp|udp` via aiodns (encrypted first, TURN before
  STUN).
- `DiscoveryCache` (`$XDG_CACHE_HOME/stanza-im/discovery.json`): positives 24 h,
  negatives 10 min; `refresh()` isolates the two sections and
  `effective_endpoint()` implements the auto/manual choice. Runs as a
  background task after `session_start`; "Detect again" calls
  `refresh_services()`.

### 14.8.1 Local History Manager (`ui/history_manager.py`, `core/history.py`)

- `HistoryManagerDialog` is opened from the roster contact context menu, the
  Actions menu and the chat toolbar's history button; it is a **reused
  singleton** (`MainWindow._history_manager`).  Closing it calls `done()`,
  which sets `_released`; `showEvent` and `open_for` reset that flag so a
  reopened dialog loads again instead of staying empty (a released dialog
  short-circuits every async load).
- Local search/filter fields use Qt's built-in clear button
  (`setClearButtonEnabled(True)`): roster, bookmarks, events, notes,
  conference/share/history/media/emoji and the XML-console JID filter.
- `core/history` pools one SQLite connection per JID (`WAL`).  An empty JID is
  refused (`_connection` raises `sqlite3.OperationalError`, `_path` maps it to
  a non-colliding name), so no nameless `<HISTORY_DIR>/.sqlite3` store is ever
  created.  The `messages` table stores the XEP-0359 server `stanza_id` in its
  own column (schema version 2, unique partial index) separately from
  `archive_id`/`origin_id`/`message_id`; `timestamp_for_ref` and
  `entry_by_ref` resolve all of them.
- The manager's per-contact `_dates` are read once on selection; clicking a
  calendar day that is not among them re-reads `history.dates_async` first
  (`_recheck_date_async`), so days added by a MAM backfill after the dialog
  opened are highlighted and load their messages. Days, search buckets and
  media calendar dates are **local** (the SQLite `local_day` function shares
  `local_date` with the UI; legacy timezone-less rows stay local wall-clock),
  and message timestamps are shown via `format_local_datetime`; SQLite storage
  and XMPP/MAM/read cursors remain UTC.
- The «Все контакты» toggle (`_btn_all_contacts`) searches every JID with a
  local store (`history.list_history_jids`, in a worker thread), filters the
  left tree to the contacts with matches (`_catalog_filter`, groups expanded
  only here) and lists `contact · date · count` rows; picking one opens that
  contact's matched day (via `_pending_date`) and highlights the match. A
  draggable `ui/resize_handle.VerticalResizeHandle` under the results resizes
  them (session-only, 40–400 px).
- The right pane is a `QTabWidget`: «Текст» keeps the existing search,
  results, messages, day navigation and export; «Фото», «Видео» and «Аудио»
  each have a live filename filter and the same icon-only
  «За все время»/«Все контакты»/«Искать на сервере» mode buttons (text and
  media states are independent). Media rows come from
  `history.media_entries`/`include.media.media_items_from_entry` (SIMS URL or
  a body URL, including OMEMO `aesgcm://`), are grouped by month and drawn by
  `ui/history_media.HistoryMediaView` as fixed cards. The grid renders at most
  80 cards at once and grows the page when the scroll approaches its end, so
  all-time/all-contacts catalogs do not build thousands of widgets on the UI
  thread. Media tabs default to
  «За все время»; with it off a «За сегодня»/«За YYYY-MM-DD» context line is
  shown. The filename filter is debounced. «Все контакты» builds a local
  catalog across all histories; «За все время» groups every month with a bold
  header and horizontal rules. Media months and day filters use local dates;
  a UTC timestamp near midnight belongs to the corresponding local day. Images use `MediaPreviewService`;
  `ui/media_meta.MediaMetadataService` fills video thumbnails and audio/video
  duration in the background (PyAV when available) and caches them in
  `MediaCache` (new `duration` field). Failed preview/metadata URLs are
  negatively cached for 10 minutes; remote PyAV opens time out and non-ASCII
  HTTP paths are percent-encoded. Chat video previews use that PyAV frame
  as the `<video poster>` and keep inline playback for decodable codecs; when
  QtWebEngine reports `videoWidth === 0`/an error (HEVC/H.265), `_ACTION_JS`
  replaces the player with a clickable poster card. A click pauses inline chat
  media and opens `MediaViewer` immediately; closing a viewer opened from the
  chat returns focus to the active composer (History Manager viewers do not);
  the viewer resolves/decrypts the original itself (audio has an
  in-app Qt Multimedia mode; image/audio viewers never import `QtWebEngine*`
  or create the default WebEngine profile — WebEngine is loaded lazily by
  `MediaViewer._ensure_webengine` only for video, respecting
  `webengine_mode=off`/`chat.renderer=qml`; `_ensure_webengine` rechecks
  availability before its module cache, and when disabled the video viewer
  goes straight to the cached local Qt Multimedia path) and reports a real
  download failure through `load_failed`, shown as «Файл не найден» in the tab.
  `MediaPreviewService.ensure_original[_async]` resolves local `file://`
  URLs/absolute paths directly without HTTP or media-cache writes (missing
  files raise/report); async worker callbacks are delivered on the GUI thread
  through queued signals, and download/decode failures are logged separately
  (`media preview download failed` / `media preview decode failed`). WebP
  thumbnails/avatars/viewer images decode through Qt first and fall back to a
  PyAV first-frame decode (including animated WebP) when the Qt WebP
  imageformat plugin is unavailable (`include/images.decode_image_bytes`).
  `MediaViewer(..., local_source=True)` (also detected
  from a file URL, used for vCard photos) loads that original and keeps only
  Save as in the image overlay, hiding Copy link/Share for a local file;
  saved copies skip a same-file copy. Remote viewers retain all three actions.
  A video codec/decode
  error — or `loadedmetadata` with `videoWidth === 0`/`videoHeight === 0`
  (HEVC may play audio without an `error` event), including a failure queued
  before the QWebChannel bridge is ready — retries once with a downloaded
  local file in Qt Multimedia and otherwise shows «Не удалось воспроизвести
  видео» with an external-browser fallback.
  Qt Multimedia uses software HEVC/H.265 decoding by default (the hardware
  VAAPI path segfaults on seek); a seek made before `LoadedMedia` is queued,
  and the slider seeks on drag, release and keyboard actions.
  The media context menu offers copy
  link, «Перейти в чат» (joined conferences only) and «Перейти к сообщению»;
  the chat jump waits for the history window and focuses an existing tab
  without re-applying its read anchor. It verifies that the target message node
  is actually in the WebEngine DOM (a 500-node window mirrored by
  `ChatWidget._rendered_keys`), prepends the missing contiguous slice between
  the target and the oldest rendered row (`_ensure_entry_rendered`), and only
  then scrolls. The jump target is re-centred for a 2 s settle window by the
  scroll poll so late media/avatar layout cannot move it out of view; a manual
  wheel cancels that re-centring. «Перейти к сообщению» in the already
  open contact/day only highlights the matching block (no media reset or day
  rebuild); a different day/contact takes the normal load path.
- Media server mode uses ordinary XEP-0313 MAM, not a XEP-0431 `http*` query:
  `JabberClient.fetch_mam_media_page` walks backwards with RSM `before`, so
  the newest media is shown first and older pages are appended when the grid
  is scrolled down. Sparse pages (one media among 100 messages) are fetched
  automatically while the active grid is near its bottom (bounded); text
  server search still requires `urn:xmpp:fulltext:0`; media server mode
  requires MAM. MAM rows now retain `media` (and bodyless media rows are
  kept), and 1:1 OMEMO MAM rows are decrypted before media extraction.
- A per-conversation `mam_sync` row in the SQLite store keeps the continuous
  `low`/`high` archive range and `complete_down`. The server media mode seeds
  the local catalog first, starts older MAM pages from `low`, and closes new
  gaps above `high` with `fetch_history_mam_after_bounds`; the continuous
  old range is then reused without re-querying it. All MAM page rows (text and
  media) are stored via `store_many_async`, and local/server media items are
  deduplicated by any matching archive/stanza/origin/message id (URL/time
  fallback).

### 14.8.2 Notes (Notes plugin, `stanza_im/plugins/notes/`)

- Notes are stored on the server in XEP-0049 private XML storage under the
  Miranda payload `http://miranda-im.org/storage#notes`. `JabberClient.
  get_notes()` sends one `iq get` (`<query xmlns='jabber:iq:private'><storage
  xmlns='…notes'/></query>`) and returns `[{title, tags, text}]` from
  `_parse_notes`; `set_notes(notes)` sends the **whole** set in one `iq set`
  (`<note tags='a, b'><title>…</title><text>…</text></note>` per note). The tags
  string is stored/read verbatim (comma-separated; split with `strip`).
- The plugin's tab (`ui/notes_widget.py`) is a search box, a tag filter
  (`QComboBox`, first entry «Все теги» = no filter, then the tags collected from
  all notes), the note titles (`QListWidget`) and the bookmarks-style bottom
  toolbar (Открыть `ok.png` / Создать `about.png` / Изменить `edit.png` /
  Удалить `process-stop.png`). Double-click or «Открыть» opens `NoteDialog`
  (title / tags / text); a save re-sends the set and rebuilds the list; delete
  asks for confirmation. The list's **context menu** (Открыть / Изменить /
  Переслать `send-arrow.svg` / Удалить, like the bookmarks tab) shares a note as
  `title\n\ntext` (tags excluded) through the `share` callback the plugin passes
  (`MainWindow._on_share_requested`), i.e. the normal ShareDialog flow. `set_notes` replaces the whole set, so `add_note`
  fetches the server set first and merges (never losing existing notes, even
  when the tab was never opened); all notes I/O is serialised by an
  `asyncio.Lock` and a successful add emits `note_added(True)`. `reload()`
  re-fetches on tab activation (and `on_client_ready` preloads it); a server
  without `jabber:iq:private` shows `notes_no_private_storage` and an empty
  list (the plugin stays enabled).
- While the plugin is active (`MainWindow._notes_feature`) the message menu
  gains **«В заметки»** (after «Переслать», gated by `window.
  __stanzaNotesEnabled` set from `ChatWindow.set_notes_enabled`). It delivers
  the message in the Forward format (`[date] sender: body`, **local** time) as
  `stanza:tonote:` → `ChatWidget.note_requested` → `MainWindow.
  _on_note_requested`, which appends a note via `NotesWidget.add_note(title,
  text, "Сообщения")` (title `@<room name or nick> <date> <time>`, fixed tag
  «Сообщения») and shows an OSD notice when `notifications.osd_enabled`.
  The flag is stored on `ChatWidget` and re-applied when an idle tab resumes,
  so both this menu and the selected-text menu survive suspension.

### 14.8.3 Attention (XEP-0224, `stanza_im/plugins/attention/`)

- The plugin installs `MainWindow._attention_feature = "urn:xmpp:attention:0"`
  and a contact-menu hook. The 1:1 chat bell (`ChatWidget.set_attention_enabled`,
  right of the call button) is **visible only while the plugin is active** and
  **enabled** when the peer counts as supporting attention — it advertises the
  namespace (`JabberClient.supports_feature`, refreshed by `contact_caps` and
  `MainWindow.apply_attention_support` on tab open) **or** it has ever sent us an
  attention request (`MainWindow._attention_seen`, filled by the plugin). Psi+
  often sends `<attention/>` without announcing it in caps, so the "proven by
  receipt" unlock keeps the bell/menu usable for it. The menu entry («Привлечь
  внимание», after «Отправить контакт…») is enabled on the same condition.
  `on_client_ready` (called by `MainWindow` after login) binds the plugin to the
  live client, since a plugin enabled before login has no client to subscribe to.
- Sending: `JabberClient.send_attention(jid)` delegates to slixmpp's
  `xep_0224.request_attention`, which builds a bodyless `<message
  type='headline'><attention xmlns='urn:xmpp:attention:0'/></message>` (headline
  per XEP-0224 §3, so it is not stored offline). Receiving: slixmpp's `xep_0224`
  plugin raises its own `attention` event for an incoming `<attention/>`;
  `JabberClient._on_attention_event` (subscribed in `_register_handlers`) turns
  it into `attention_received(from)`. The core `message` event only fires for a
  stanza with a `<body>`, so a bodyless attention never reaches `_on_message`
  (its earlier detection was removed); no chat message is ever rendered.
- The plugin answers the event with `resources/sounds/effects/door_bell.wav`
  (`SoundPlayer.play_file`), an OSD («Пользователь {name} пытается привлечь ваше
  внимание») and an Events entry, gated by `[plugin_settings.attention]`:
  `cooldown` (1–99 s, incoming per-contact throttle), `allow_dnd` (notify while
  our status is «Не беспокоить»), `play_sound`, `show_events`. The settings
  dialog is `ui/attention_settings_dialog.py` (opened via `open_settings`).

### 14.8.4 Notifications Digest (`stanza_im/plugins/digest/`)

- Category «Уведомления» (icon `attention.svg`); no settings. While the plugin
  is active it keeps a single **sticky** OSD on screen whenever there are unread
  messages from contacts (1:1 and MUC private messages) or mentions in
  conferences. The title is «У вас новые непрочитанные сообщения:», the body is
  «N новых сообщений от M контактов» and/or «K упоминаний в J конференциях»
  (each line only when non-zero).
- It subscribes to `MainWindow.unread_changed` (emitted from `_bump_unread`,
  `_reset_unread`, `_recount_unread`) and recomputes the numbers from
  `_unread_chats`: a key in `MainWindow._conference_chat_keys`
  (`_conference_roster`, `_muc_self_nicks`, the persisted `_known_conferences`
  seeded from `known_contacts` at startup/profile switch, `_bookmarks` and
  `_is_conference_jid`'s configured-service/domain rules) counts only its
  `mentions`, every other key counts its `unread` — so a room with restored
  unread is not counted as a contact before it is joined. A non-conference key
  with no visible roster row is skipped (an old one-off chat or an unjoined
  room never inflates the "contacts" line; the stored counter is kept). The
  sticky OSD is
  created/updated through `OsdManager.show_sticky`/`update_sticky` and dismissed
  when nothing is unread. It is **gated on being logged in** (`_refresh`
  dismisses while `app._client` is `None`), so restored pre-login counters never
  pop a digest on the login screen. Closing it (its close button, `on_close`)
  remembers the total and keeps it hidden until the total grows again; clicking
  it opens the **Events tab** when there are unread events
  (`MainWindow._show_events_tab`, which also shows and raises a hidden or
  minimised main window), otherwise the next unread conversation after the
  current one (`MainWindow._next_digest_unread_key`, using the same
  conference/roster rules as the counter). The cycle skips the current unread
  chat and wraps around; when only the current chat is unread the click is a
  no-op. `deactivate` disconnects the signal and calls `dismiss_sticky`.

### 14.8.5 Notification Priority (`core/notification_priorities.py`)

- Each contact (and each conference room) can be assigned a notification
  priority «Высокий»/«Обычный»/«Низкий» from the roster contact context menu
  («Приоритет уведомлений», between «Подписка» and «Управление OMEMO»; the room
  rows carry it too) and from a group header menu (applied to every member).
  Only `high`/`low` are stored; `normal` is the absence of an entry.
- The map is kept per profile (`notification_priorities.json`) and mirrored to
  the private PEP node `urn:xmpp:notification-priority:0` (access `whitelist`;
  `JabberClient.get/set_notification_priorities`). On login the server values
  are merged in (the server wins for a stored contact) and a change publishes
  the whole set. A local entry missing from the server is uploaded after the
  sync, so a change made while an earlier publish failed is not lost. The node
  is published by `core/private_pep.py` (raw IQ + XML `publish-options`). The
  account's resources subscribe to the node (`_subscribe_own_pep`); a live
  `notification_priorities_updated` event replaces the local map, and a
  window-activation refresh is the fallback.
- The **effective** priority of a message is the user setting (`high`/`low`)
  over the XEP-0131 `Urgency` header (`JabberClient._shim_urgency`; `medium`
  maps to normal). Handling: `low` suppresses only the message OSD (unread /
  mention counters and the Digest are unchanged); `high` shows the normal
  message OSD **and** a sticky «У вас новые важные сообщения:» OSD
  (`OsdManager.show_sticky("priority", …)`, icon `high-priority.svg`) counting
  the `important` unread messages; `normal` keeps the current behaviour. Only
  messages are affected (typing/status OSDs are not). The `important` counter is
  a field of the unread record (`core/unread_state.py`, `_bump_unread(
  important=True)`).

### 14.8.6 Ad-hoc commands (`ui/adhoc_dialog.py`)

- `AdhocDialog(client, jid)` browses a service's XEP-0050 command list, executes
  one and walks its data form. The command list carries an «Выполнить» button
  (`adhoc_execute`) enabled only while a command is selected
  (`itemSelectionChanged`); double-click still works. A form step whose server
  sends no `<actions/>` gets an «Отправить» button (`adhoc_submit`) that
  submits the XEP-0050 default action `complete`.
- The roster contact context menu offers «Выполнить команду» right after
  «Приоритет уведомлений» (`MainWindow._build_adhoc_menu`): one entry per known
  resource (`bare/resource`), or a single «пусто» entry targeting the bare JID
  when the contact has no resource. A server JID (a transport, no `@`) always
  targets the bare JID and its empty `resources[""]` (bare presence) is filtered
  out, so a blank entry / a `bare/` (unparseable) target never appears. Picking
  one opens `AdhocDialog` for that target.
- The dialog is opened **non-modally** (`setModal(False)` + `show()`, the
  reference kept in `_adhoc_dialogs` and dropped on `finished`) from both the
  service browser and the roster contact menu. Other dialogs are still modal
  (future work).

### 14.9 Event System

```
slixmpp event → handler → emit(event_name, *args) → UI callbacks
```

| Event Name | Arguments | Description |
|------------|-----------|-------------|
| session_started | — | Session established |
| presence_changed | bare_jid, show, status | Contact presence update (agg. per bare JID) |
| roster_received | items | Initial roster download finished |
| roster_item_added | item | Contact added |
| roster_item_removed | jid | Contact removed |
| message_received | from, body, timestamp, unstyled | Incoming 1-on-1 message |
| message_failed | jid, body, error | Message delivery failed |
| groupchat_message | room, nick, body, ts, archived, archive_id, unstyled, …, stanza_id | Incoming MUC message (stanza_id = XEP-0359 id) |
| groupchat_presence | room, nick, show, status | MUC presence |
| auth_failed | — | Authentication error |
| disconnected | — | Connection lost |
| stream_resumed | — | Stream resumed via XEP-0198 (no full re-login) |
| sm_enabled | — | Stream management enabled |
| sm_failed | — | Stream resumption failed (full reconnect) |
| sm_disabled | — | Stream management disabled/reset |
| csi_enabled | — | Server supports XEP-0352 |
| tls_required | — | Required STARTTLS not offered by the server |
| connection_info | dict | Endpoint/security state for the info icon |
| services_discovered | dict | File-proxy + STUN/TURN discovery result |
| message_corrected | jid, … | Incoming XEP-0308 correction applied |
| groupchat_message_corrected | room, … | Incoming MUC correction applied |
| subscribed | jid | Subscription accepted |
| unsubscribed | jid | Unsubscribed |

### 14.10 High-Level API

```python
client.connect_async()          # Connect to server
client.disconnect()             # Graceful disconnect
client.send_message(jid, body)  # Send 1-on-1 message
client.send_presence(show, status)  # Set presence
client.send_chat_state(jid, state)  # Typing indicator
client.request_roster()         # Fetch roster
client.get_roster_snapshot()    # Return current roster as list of ContactInfo
client.get_contact(jid)         # Look up a contact by bare JID
client.add_contact(jid, name)   # Add + subscribe
client.remove_contact(jid)      # Remove + unsubscribe
client.join_muc(room, nick)     # Join MUC room
client.leave_muc(room)          # Leave MUC room
client.send_muc_message(room, body)  # Send to MUC
client.get_vcard(jid)           # Request vCard
client.connection_info()        # Dict: mode/TLS/SASL/keepalive/SM/CSI/server/cert
client.set_client_active(bool)  # XEP-0352 active/inactive
client.resume_expected()        # True if XEP-0198 may resume the stream
client.discover_transfer_services()  # File proxy + STUN/TURN (cached)
client.refresh_services()       # Force re-discovery
client.discovered_services()    # Last discovery result
client.upload_http(jid, path, caption="")   # XEP-0363 upload
client.edit_message(jid, body, replace_id)  # XEP-0308 correction
client.publish_mood(key, text="")      # XEP-0107 PEP publish
client.publish_activity(group, sub="") # XEP-0108 PEP publish
client.fetch_pep(jid)           # XEP-0080/0107/0108/0118 items → contact_pep_updated
client.supports_calls(bare, video=False)  # XEP-0115 caps check for call gating
client.ice_servers()            # STUN/TURN (XEP-0215 → settings → SRV)
client.start_call(jid, video=False)   # XEP-0167/0176 A/V call
client.answer_call(sid, accept, video=False)
client.end_call(sid)
client.join_muji(room, nick, video=False)  # XEP-0272 conference
client.leave_muji(room)
```

### 14.10.1 Extended Presence (XEP-0080/0107/0108/0118)

- The four PEP nodes (`http://jabber.org/protocol/{geoloc,mood,activity,tune}`)
  are advertised with `+notify`. PEP notifications are bodyless
  `<message type='headline'><event xmlns='http://jabber.org/protocol/pubsub#event'>`
  stanzas, so they never reach slixmpp's `message` event (which requires a
  `<body>`); a "PEP Event" `MatchXPath` stanza handler registered in
  `_register_jingle_handlers` routes them (together with XEP-0490 MDS events) to
  `JabberClient._maybe_mds_event`/`_maybe_pep_event`, which parse them into
  `client.pep_data[bare_jid][kind]` and re-emit them as
`contact_pep_updated(jid, kind, data)` — so roster mood/activity icons and the
   tooltip refresh live without a vCard fetch. `fetch_pep(bare)` pulls
   the current nodes (`pubsub/items`, `max_items=1`) when a profile opens and
   on presence (`_maybe_refresh_pep`, gated by an in-flight guard plus a
   per-contact 15 s `time.monotonic` cooldown): a contact's online presence
   triggers a pull even though the server never pushed a XEP-0163 event, and a
   burst of presences collapses to a single fetch.
- Contacts are additionally **subscribed** to the four nodes (XEP-0163) on
  online presence and roster add (`_ensure_pep_subscription`,
  `xep_0060.subscribe`, in-flight guard, 300 s retry cooldown on failure),
  re-subscribed on every `session_started`/`stream_resumed` (servers drop
  subscriptions on session end) and unsubscribed on roster removal
  (`_unsubscribe_pep`); a `pending`/error subscription state counts as a
  failure. The `connection.pep_sweep_interval` setting (seconds, `0` = off)
  arms a periodic fallback sweep that re-pulls online contacts' nodes through
  the same `_maybe_refresh_pep` guards for servers that never forward PEP
  events; the sweep pauses while the user is idle
  (`client.set_pep_sweep_paused`, tied to the auto-status inactivity timer)
  and stops on disconnect.
- `include/pep.py` builds/parses mood (`<mood><key/><text/>`), activity
  (`<activity><group><sub/></group><text/></activity>`), tune and geoloc
  payloads, parses the bundled Jabbim icon packs
  (`resources/moods/<pack>/*.cfg`, `resources/activities/<pack>/*.cfg`) and
  formats a summary (`format_summary`).
- The roster bottom bar has two icon-only buttons: a smiley menu
  ("Mood" + nested "Activity" groups/sub-activities + "None", with pack icons)
  that publishes via `publish_mood`/`publish_activity` and persists
  `status.mood`/`status.activity` (republished on `session_started`); its actions
  are checkable and `MainWindow._sync_pep_checks` (on `aboutToShow`) marks the
  active mood/activity, including the first-level activity group entries
  (`submenu.menuAction()`), like the tray status menu. The `edit.png` button opens
  `StatusMessageDialog` (multiline, preloaded from
  `status.message`); the edited text is sent with presence.
- Contacts' mood/activity/tune/location are shown in the roster tooltip
  (`MainWindow._roster_tooltip`) and on the vCard "Status" tab
  (`mood`/`activity`/`tune`/`location`), updated live via
  `_on_contact_pep_updated`.

### 14.10.2 Jingle RTP Calls & Muji (XEP-0167/0176/0215/0272/0293/0294/0339/0353/0482)

- 1:1 calls live in `xmpp/jingle_rtp.py` (`client.rtp_calls`). The single
  Jingle IQ handler (`JingleRtpManager`) is routed by `JabberClient._dispatch_jingle_iq`
  (RTP/ICE content or a known call `sid` → calls, otherwise file transfer). The
  RTP `<description>` (Opus/telephone-event/VP8/H264, SSRCs), ICE-UDP
  `<transport>` (ufrag/pwd/candidates) and DTLS `<fingerprint>` are built from /
  converted to SDP so `aiortc` (`xmpp/media.py`) provides ICE, DTLS-SRTP and RTP.
  Candidates are offered in `session-initiate`/`accept` and trickled via
  `transport-info`. The SDP↔Jingle conversion preserves `rtcp-mux` (always
  advertised in our `<description>`), codec fmtp `<parameter>`, `<rtcp-fb>`
  (XEP-0293), `<rtp-hdrext>` (XEP-0294), `<source>`/`<ssrc-group>`/`msid`
  (XEP-0339) and the `senders` direction, groups the contents with a BUNDLE
  `<group>` and echoes the peer's `<trickle/>`/`<renomination/>` transport
  options, so libwebrtc peers (Conversations) leave their *connecting* state.
  Peers advertising `urn:xmpp:jingle-message:0` are rung with
  XEP-0353 propose/proceed first: before targeting, a live `disco#info` is
  run for every available resource whose caps lack JMI (the old single-resource
  check hid a second phone); the propose then goes to every JMI-capable
  resource's full JID with `<private/>` + `<no-copy/>` hints (XEP-0280 §9), so a
  non-JMI desktop is not carbon-copied and cannot reject the call for the
  phones; without a JMI resource it falls back to the bare JID. A reject from
  a directly addressed device is honoured; the non-JMI ignore applies only to
  the forked bare-JID propose. slixmpp only
  fires the `message` event for
  stanzas with a `<body>`, so bodyless propose/retract and XEP-0482 invites have
  dedicated `MatchXPath` handlers; proposals are answered with
  `client.answer_proposal` (`proceed`/`reject`), the proposed media kind comes
  from all `<description>` elements (`_propose_media` returns video when any of
  them is a video m-line), and the following
  session-initiate is auto-accepted. A busy/reject from a resource whose caps
  lack `urn:xmpp:jingle-message:0` is ignored while another resource of the
  account advertises JMI (a desktop client must not abort the call the phones
  are still ringing for); the fallback `peer_full` is the best JMI-capable
  resource.
- Capability gating mirrors Conversations: `client.supports_calls(bare, video)`
  checks the peer's XEP-0115 caps (`jingle:1 + ice-udp:1 + rtp:1 + dtls:0 +
  rtp:audio [+ rtp:video]`). The roster contact context menu and the chat
  toolbar show a "Call → Audio/Video" menu enabled only for capable contacts;
  since `set_call_support` otherwise depends on the `contact_caps` event,
  `MainWindow._apply_call_support(jid)` re-applies it from the current caps
  whenever a 1:1 tab opens.
- STUN/TURN: `client.ice_servers()` merges XEP-0215 `urn:xmpp:extdisco:2`
  services (with credentials) with `connection.stun_turn_*` and SRV discovery.
- `ui/call_window.CallWindow` / `IncomingCallDialog` provide the call UI;
  both label the peer with its **roster name** (`MainWindow._call_display_name`,
  the bare JID when unknown — `call_incoming`/`call_proposed` carry the full
  JID); the incoming prompt puts Reject at the left edge and Accept at the right,
  and the incoming prompt and an **audio** call window show the peer's avatar
  (or the default placeholder, `MainWindow._call_avatar`) centered, with the name
  and the call message below it (a video call shows the video surface instead).
  Remote video frames are painted by `VideoView` with a translucent nickname
  caption over the image, and every control is **icon-only** (tooltips, no
  labels) using `resources/images/16x16/actions/` via `call_window._icon`:
  `mic`/`mic-off`, `camera`/`camera-off` (webcam glyph), `speaker`/`speaker-off`,
  red `call-hangup` and green `call-accept`. Every control is flat (`autoRaise`
  on a `QToolButton`, `setFlat` on a `QPushButton`), and the 1:1 control strip
  is its own widget with a minimum width so the buttons stay below the video.
  The call-window mute/camera buttons
  toggle the **outgoing** capture (silence / black frames via
  `set_audio_enabled`/`set_video_enabled`, no SDP renegotiation) and never
  affect the received stream — the remote view stays visible. A
  `speaker`/`speaker-off` button mutes the **remote** audio (`receive_toggled` →
  `rtp_calls.set_call_audio_receive`, the same knob Muji uses per participant).
  One **video-mode combo** button (icon = the active source) offers «Без видео» /
  «Камера» / «Область экрана» / «Весь экран» (`video_mode_requested` →
  `rtp_calls.set_screen_share(key, "screen", region)`; *key* is the call sid or
  the Muji room — every session of the room is switched). «Без видео» disables
  the track, «Камера» restores it; in Muji the combo gates the whole room
  (`_all_cam`) while the per-party toggles stay. The region picker
  (`ui/screen_region_dialog.py`) is an **opaque** virtual-desktop overlay that
  paints a screen snapshot (dimmed outside the selection, bright inside) so it
  works without a compositor; drag a rectangle (`Esc`/right click cancels),
  clamped to the monitor under its top-left corner.
  `media._VideoCaptureTrack.set_source("screen"|"region", region)` switches the
  source live with no renegotiation (the camera opens lazily); the screen is
  grabbed with `QScreen.grabWindow` on the GUI thread and paced by its own
  90 kHz clock at `devices.screen_share_fps` (default 5), so it is not re-sent
  at the camera's 30 fps. A shared monotonic 90 kHz timestamp survives
  screen ↔ camera switches: returning to the camera rebases its clock instead
  of restarting at zero, and `AiortcCall.set_video_source` resets the
  VP8/H264 codec and requests a keyframe for the new resolution. A video
  encoder failure is caught, the codec reset and that one frame dropped, so
  the RTP sender keeps running. It is downscaled only to fit the
  `devices.screen_share_max_width`×`screen_share_max_height` box (default
  1920×1080; a smaller region is sent unchanged, never upscaled). The shared
  `include/screen.py` (`grab_region`/`grab_screen`, also used by the OSD) handles
  the DPR and the "region grab ignores the position" fallback. Wayland warns.
  The UI mode stays distinct (`"screen"` for a whole monitor, `"region"` for a
  rectangle), so a full-monitor share selects the screen button, not region.
  A duration counter (`format_duration`: `MM:SS`, `HH:MM:SS` past an hour) runs
  from the call becoming active (`start_duration`) and from the first active
  Muji session. The call state is `ringing` → `connecting` (on `session-accept`)
  → `active` only when the peer connection reports `connected`; a failed media
  connection ends the session with `connectivity-error`.
  Preferences → **Calls** has three tabs: **Devices** (microphone/speaker/
  camera from `devices.*`, the camera's supported modes
  `devices.camera_mode` applied to PyAV's v4l2 open (`Format_Jpeg` maps to
  `mjpeg`, a mode without a pixel format is normalised to the camera's MJPG
  entry, and a decode failure falls back to auto), plus mic/speaker/camera
  self-tests, disabled during a call and stopped by a 1 s monitor when a call
  starts; the camera preview closes with the dialog and releases `QCamera` on
  hide, so it never keeps the device busy for the call (`_VideoCaptureTrack.
  stop()` only marks the track and, while `_decode_inflight` is set, defers the
  PyAV close; the worker's `finally` schedules the close on the event loop, so
  a cancelled future cannot free the decoder under it; a localized `av.open`
  failure is decoded by `decode_ffmpeg_error`), **Codecs** (`calls.audio_codec`/`video_codec` via
  `RTCRtpTransceiver.setCodecPreferences` before the offer/answer,
  `calls.audio_bitrate_kbps`/`video_bitrate_kbps` applied by the
  `xmpp/media.py` encoder shim (the video value is a hard cap; REMB may lower
  it through a loss-aware controller: hold 5 s with no loss then 5% steps,
  15% steps at 1–5% loss, immediate following above 5%), and the outgoing camera
  `calls.video_max_height` downscale cap) and **Screen** (the screen-sharing
  output box and frame rate). A live call (and a Muji conference) additionally
  has an icon-only quality menu: video bitrate 200/500/1000/1500 kbps (default
  1000) and resolution source/1080/720/480/360, applied through
  `JingleRtpManager.set_call_video_quality` to the live encoders
  (`target_bitrate`, aiortc recreates the codec with a keyframe) and the
  capture track (downscale only). The choice is persisted in the config,
  Preferences changes are also applied to an active call, and
  `VideoRateController` applies the loss-aware REMB policy; a local
  luma-difference motion detector boosts the target by 10% every 500 ms on a
  moving, low-loss scene so recovery does not wait for REMB; it is opt-in
  (`calls.motion_boost`, default off; toggling it applies to active tracks
  through `AiortcCall.set_motion_boost`, capped by the latest REMB). A
  microphone, remote-audio or camera
  toggle is stored on the `CallSession` (`audio_enabled`,
  `remote_audio_enabled`, `video_enabled`) immediately, so a choice made while
  ringing survives `_bind_call`; `AiortcCall` applies the stored value when
  `add_audio()`/`add_video()` or the remote audio receiver creates the tracks,
  and `CallWindow` opens with that state. `CALL stats`
  also records `in_video`/`in_audio`, incoming/outgoing loss, REMB, FPS,
  motion peak, target and `lag_peak`; the first sample logs the nominated ICE
  pair. `include/network_quality.py` classifies the snapshot into four levels
  (plus unknown); the call header shows the `ui/network_quality.py` signal-bar
  icon with a tooltip naming the reason (incoming/outgoing loss, REMB-limited
  target, event-loop lag) and its values. This network button is the single
  bitrate/quality control: its menu holds outgoing bitrate/resolution and
  `calls.incoming_max_kbps`; the info button stays separate. Preferences →
  Calls → Codecs mirrors the incoming limit; the receiver's
  `RemoteBitrateEstimator` clamps the REMB it sends, asking the peer to lower
  its video (advisory only — a non-cooperative peer may ignore it). A 1:1
  video call opens with a responsive PiP self-view (`calls.pip` is the default
  for new calls): the frame is anchored to the displayed image rectangle,
  mirrored for the camera and unmirrored for screen sharing, throttled to
  15 fps, and paused while the window is hidden. The local preview is scaled
  to 320×180 before the RGB conversion; incoming video is converted to the
  current window size, and the view uses `FastTransformation`, so rendering
  does not scale a full 720p frame while the transmitted stream and bitrate
  stay unchanged. The in-call PiP button is local to the current window;
  changing the preference does not alter an open call. Before the engine call
  the same preview uses a
  standalone capture: outgoing ringing starts it immediately; the incoming
  prompt shows a small self-view above Accept/Reject and stops it before the
  engine takes the camera. A watchdog logs
  GUI event-loop stalls above 250 ms (aioice's consent transaction times out at
  0.5 s). `_install_consent_retry` replaces the `aiortc.rtcicetransport`
  `Connection` with a subclass whose consent probes retransmit twice
  (0.5 + 1 + 2 s), so a lossy Wi-Fi path does not close a healthy RTP call.
  Host candidates come from `include/routing.py`: the kernel's default-route
  source is used (fallback to all addresses; IPv6 only with a real default
  route), so link-down Docker/LXC/host-only addresses are not advertised.
  An unexpected `connectionState=closed`/consent expiry waits a 2 s grace: a
  `session-terminate` arriving in that window closes the call normally, while
  otherwise the window stays with «Соединение потеряно» and a «Перезвонить»
  button that starts a new call in the same audio/video mode. A remote
  `session-terminate success` keeps the last frame with a «Звонок завершён»
  overlay until the user closes the window; a local hangup still closes it
  immediately. A late terminate for an already removed session also closes the
  lost window. Any `call_failed` with an open window uses that state.
  Audio changes are pre-call and a codec change needs renegotiation. An info button
  (`info.svg`) is a toggle showing one compact line under the header with the
  outgoing/incoming codec and resolution and the target/actual bitrates (audio
  calls show the codec and bitrate only), refreshed by the duration timer
  while visible. The codecs are parsed from the negotiated answer
  (`sdp_media_codecs`), the sizes come from the capture track and the decoded
  remote frame, and the actual rates from the sender/transport octet counters
  sampled every 2 s (aiortc exposes no per-stream received bytes, so the
  incoming figure is the transport total); Muji shows the line under its title
  with the first session plus its session count. The 1:1 header is one row:
  bold nick + gray `(state)` on the left, session duration on the right. A green peer view (a missed
  initial keyframe) recovers through `request_video_keyframe`: the VP8/H264
  encoder shim forces the next I-frame, requested when the media connects,
  after a source/resolution change and after the first real video frame; black
  frames keep the last real size and a failed camera open is retried. The
  mic meter and the capture track read the `QAudioSource` stream directly
  (`io.read()`/`readyRead`) instead of waiting on the QIODevice's
  `bytesAvailable()` (which can report 0 while audio streams, freezing the
  meter and sending call silence).
  Capture/playback pick a device-supported format and feed aiortc s16/stereo/
  48 kHz 20 ms frames; matching frames bypass aiortc's audio resampler (the
  compatibility shim patches the aiortc encoder classes, never the immutable
  PyAV `AudioResampler`, to survive an FFmpeg `EINVAL`). If the *controlled* ICE
  agent stalls, `_nomination_fallback` waits 5 s for the peer's own
  `USE-CANDIDATE` (Conversations, the Jingle initiator, never sends one, so ICE
  stays `checking`) and only then switches aioice to controlling — with the
  tie-breaker forced to its 64-bit maximum so we deterministically win any
  RFC 8445 §7.3.1.1 role conflict instead of caving to a peer's 487 — and
  re-runs the best succeeded pair's check so a real `USE-CANDIDATE` is sent
  and ICE completes;
  `AiortcCall.close()` cancels the
  pending aioice checks to stop STUN retry tracebacks.
- Muji (`xmpp/muji.py`, `client.muji`): participants advertise a `<muji>`
  contents map in MUC presence; the joiner opens a Jingle session with every
  other participant's real JID tagged `<muji room='…'/>`, handles content
  add/remove and leaving, and parses XEP-0482 invites. Muji sessions never open
  a 1:1 `CallWindow` — `MainWindow._on_call_state` skips sessions whose
  `muji_room` is set — and incoming session-initiates are recorded as
  participants via the `muji_session` event → `MujiManager.note_session`, which
  matches by bare real JID (a session-only entry is a `virtual` placeholder that
  `handle_presence` merges into the real MUC nick, so one person never appears
  under both its room nick and its Jingle resource). A presence from a tracked
  participant without the `<muji/>` element (or `type="unavailable"`) means the
  peer left the call: the participant and its mosaic tile are dropped,
  `muji_updated` fires and `JingleRtpManager.end_muji_peer` /
  `MujiManager.forget_session` close our session and drop the placeholder;
  `MujiCallWindow` splits horizontally (video mosaic / status on the left,
  participant list on the right, like the MUC chat sidebar); each participant
  row shows a rounded avatar (`_rounded_avatar`, the cached vCard PNG masked to
  a circle, `set_avatars` from `MainWindow._muji_avatar`) before the nick and
  **three** icon-only toggles ("send my
  mic to this participant" via `set_call_audio`, "hear this participant" via
  `set_call_audio_receive`/`AiortcCall.set_remote_audio_enabled`, "send my video
  to this participant" via `set_call_video`, all local-only, no renegotiation);
  glyphs swap between the plain and crossed variants on state. Below the list a
  separate icon-only row (microphone, speaker and, for video conferences,
  camera) beside the red `call-hangup` "leave" button drives the devices for all
  participants: the effective per-party state is the global layer AND the
  per-party layer (`_effective`), so the global toggles leave the per-party
  configuration untouched and each channel is emitted only when it changes.
  `JingleRtpManager._bind_call` emits `call_bound` so
  `MainWindow._on_call_bound` → `MujiCallWindow.apply_states` re-applies the
  effective states to a session bound after its row was created. For video
  conferences `_MosaicVideo` shows one captioned tile per video participant
  **plus a mirrored self tile** labelled with our own nick: clicking a tile
  enlarges that participant (the rest become a bottom strip) and a "back to
  grid" button restores the grid. Own video is tapped from the local capture
  (`_VideoCaptureTrack.on_local_frame` → `JingleRtpManager._forward_local` →
  `call_local_video_frame`, only for the session marked via `set_local_preview`
  by `MainWindow._sync_muji_preview`, re-applied by `_bind_call` when the engine
  call is created) and painted by `MujiCallWindow
  .set_local_frame`. While no peer video session exists (e.g. alone in the
  room) `_sync_muji_preview` starts a standalone camera capture
  (`media._LocalPreviewCapture`, `JingleRtpManager.start_local_preview`) fed to
  the window as `muji_local_video_frame`; `_bind_call` stops it before a
  session's own capture opens the device. In a MUC chat tab the
  toolbar call button starts a Muji
  conference: `ChatWidget` emits `muji_call_requested(room, video)` (never
  `call_requested`) which `ChatWindow.open_groupchat` forwards and
  `MainWindow._on_muji_call_requested` routes to `_join_muji` (a conference
  contact's roster «Звонок» submenu calls `_join_muji` the same way). The button is
  enabled only when aiortc is available (`ChatWindow.set_muji_support`, applied
  by `MainWindow._apply_muji_support` on every MUC-tab open — `_join_muc`,
  `_on_muc_joined` for auto-joined rooms and `_on_contact_open`); it
  is a no-op on 1:1 tabs. While a conference is live the MUC call button
  doubles as its indicator: `MainWindow._sync_muji_indicator(room)` keeps it
  lit while anyone in the room (ourselves or other participants) has an
  active conference — `MujiManager.leave()` keeps the room record (joined=False)
  as long as peers continue, and drops it (emitting `muji_ended`) when the last
  participant leaves — so the indicator survives our own departure and goes
  dark only when nobody is left. It is called from `_apply_muji_support`,
  `_on_muji_updated` and `_on_muji_left` and forwards to
  `ChatWindow.set_muji_active(room, active, video)` →
  `ChatWidget.set_muji_active`, which swaps the idle `call` icon/tooltip
  (`muji_button`) for the `call-accept` glyph and an audio/video-aware
  tooltip (`muji_active_audio`/`muji_active_video` per the conference
  contents) and restores the idle look otherwise; it is a no-op on 1:1 tabs.
  The Audio/Video menu actions of the call button carry the `mic.svg` and
  `camera.svg` icons. The MUC chat shows conference lifecycle status lines
  (gated by `chat.muc_show_status`), kind-aware to the conference's media:
  `MujiManager` emits `muji_started(room, video)` once the media contents are
  confirmed — our own join (`_finalise_join`) or a peer advertising real
  contents in presence, peer-started calls included — so a preparing-only
  presence or a session placeholder never locks in a wrong audio kind, and
  `muji_ended(room, video)` when the last participant leaves;
  `_on_muji_started`/`_on_muji_ended` write the kind-aware
  `muji_started_audio`/`muji_started_video`/`muji_ended_audio`/`muji_ended_video`
  lines. `MujiManager` reports the start once per conference lifetime
  (`_started` guard, cleared when the room record drops). All call/Muji code
  logs via `stanza_im.call*` with `CALL[…]` / `MUJI[…]` markers.

### 14.10.3 User Avatars (XEP-0084 / XEP-0153 / XEP-0398)

- Avatar files live in `$XDG_CACHE_HOME/stanza-im/avatars/`, named after the
  sanitized JID key (`room/nick` for a MUC occupant, otherwise the bare JID).
  A key with characters outside `[A-Za-z0-9_.@-]` (Cyrillic nicknames, Unicode
  localparts) gets a short SHA-1 suffix (and a bounded prefix), so different
  non-Latin nicknames of the same length never collide in one cache file. A
  cached path in the old (pre-digest) format is copied to the canonical name
  by `avatars.ensure_avatar`; a MUC message uses the participant's
  `avatar_path` from the sidebar (the same file) rather than a fresh JID
  lookup, and a late cached avatar repaints that sender's messages.
- `xep_0153` advertises our vCard avatar hash in outgoing presence
  (`<x xmlns='vcard-temp:x:update'><photo>sha1</photo></x>`) and fires
  `vcard_avatar_update` when a contact's advertised hash changes;
  `JabberClient._on_vcard_avatar_update` then refetches the vCard
  (`get_vcard(bare, force=True)`), unless the hash already matches
  `_avatar_ids`.
- `xep_0084` publishes our avatar to the PEP nodes `urn:xmpp:avatar:data` /
  `urn:xmpp:avatar:metadata` (`_publish_own_avatar_async`, with the image type
  and dimensions from `include/avatars.image_mime`/`image_size`) whenever
  `set_own_vcard` stores a PHOTO, and it registers the `avatar:metadata`
  PEP interest. Incoming `urn:xmpp:avatar:metadata` events (routed through
  `_maybe_pep_event`) trigger `_retrieve_avatar` → `_avatar_data_from_iq` →
  cache. A PEP event is attributed to its XEP-0033
  `<addresses><address type='replyto'/>` JID when present (`_replyto_address`),
  so a service that relays it is resolved to the real sender; an expected fetch
  failure (`IqError`/timeout, e.g. a stale `item-not-found` node) is logged
  briefly without a traceback and remembered in `_avatar_failed` for the
  session.
- XEP-0398 bridges the two: `JabberClient._apply_avatar(jid, raw)` is the
  single sink for both the vCard and PEP paths, keyed by the SHA-1 of the
  image so an unchanged avatar is not reapplied; it saves the image via
  `include/avatars.save_avatar` and emits `avatar_updated(jid, path)`.
  `MainWindow._on_avatar_updated` reuses `_refresh_avatar` (the avatar-only
  part of `_on_vcard_received`) to update the roster row, contacts and MUC
  occupant avatars. The chat renders the sender avatar via
  `ChatWidget._user_icon`: incoming from the sender's cache, outgoing from our
  own (`ChatWindow.set_own_jid`, the bare JID; the own vCard avatar is cached
  under the bare JID and `MainWindow._own_avatar_uri` prefers the contact's
  cached path), and `ChatWindow.refresh_avatars` updates both in place. The
  message avatars are clipped by `appearance.avatar_radius` as PNG data URIs
  (`ChatWidget._rounded_avatar_uri`, cached by `(uri, radius)`; the image
  format is auto-detected and the clipped result re-encoded as PNG), so the
  QTextBrowser fallback rounds them too. The data-URI LRU is capped at 128
  entries; identical avatar bytes are not rewritten. vCard PHOTO bytes are
  saved to the avatar file and then dropped from the card/cache/event, so a
  200-contact refresh does not keep tens of megabytes of base64 in
  `ContactInfo.vcard`. A CSS fallback
  (`img.avatar { border-radius: …% }`, injected by `ChatView.set_avatar_radius`;
  `avatar_css_radius` uses **half** the setting, since CSS percentages are
  relative to the whole box while `rounded_avatar` uses the half-size) also
  rounds an image Qt cannot decode (e.g. an animated WebP) exactly like the
  rest.
- `_ensure_pep_subscription` also requests the `urn:xmpp:avatar:metadata`
  node as a fallback for servers that need an explicit PEP subscription.

### 14.11 Data Classes

```python
class ContactInfo:       # jid, name, groups, show, status, avatar_path, resources
class GroupChatInfo:     # room, nick, subject, users
```

### 14.12 XMPP URIs (XEP-0147)

`xmpp:` URIs are handled end-to-end (`include/xmpp_uri.py`):
- **Parse/build** — `parse_xmpp_uri`/`make_xmpp_uri` implement RFC 5122 /
  XEP-0147 (`xmpp:<jid>[?<action>[;<key>=<value>…]]`), percent-encoding
  preserved on round trips.
- **In chat bodies** — `tokenize_urls` (`include/utils.py`, QWebEngine path)
  and `escape_body_with_geo` (`include/geo.py`, QTextBrowser fallback) turn
  `xmpp:` URIs into clickable `<a>` anchors. In the WebEngine view a click is
  preventDefaulted by the `_ACTION_JS` document handler and relayed through the
  always-running scroll poll as a `link_clicked` (the same defensive relay as
  reply/edit/mention/geo, so the chat document is never reset by the click);
  `ChatWidget.xmpp_link_clicked`
  forwards them through `ChatWindow` to `MainWindow._on_xmpp_uri`.
- **Actions** — bare JID / `?message` opens the chat (a `body`/`thread` param
  is prefilled into the input), `?join` focuses the open room or prefills
  `JoinConferenceDialog` with the room (and persists the server in
  `connection.conference_servers` on accept), `?roster`/`?subscribe` open
  `AddContactDialog` prefilled with the JID, and unrecognized actions warn. An
  address-less `xmpp:?message;body=…` (empty JID) opens `ShareDialog` with that
  body instead.
- **Share** — the WebEngine chat context menu reads the request via
  `QWebEngineView.lastContextMenuRequest()` and always shows the app's own menu
  (never Chromium's): over media the copy/save/view entries, otherwise
  «Поделиться» for a media URL, a link or the selected text (only `http(s)`),
  the `xmpp:` bookmark/contact entries (see §14.12: `?join` → bookmark,
  `?roster` → contact, bare JID → both), «В заметки» for a selection while the
  Notes plugin is active, copy link / open in browser, copy the selection, and
  "Select all". The media
  kind comes from the `MediaType*` enum members, and an embedded image's
  shareable original URL is decoded from its `stanza:view:` link (the request's
  media URL is only the data-URI thumbnail).
  `ChatView.share_requested` → `ChatWindow` → `MainWindow._on_share_requested`
  opens `ShareDialog` (a checkable list of the roster contacts and the
  conferences we are in) and sends each target a `«Переслано:»` line plus the
  content as a XEP-0393 quote (`compose_reply_body`): 1:1 targets are echoed via
  `_display_local_outgoing` and stored in history, conferences get a groupchat
  message, and a tray notice confirms the count. When the shared content is a
  media URL, `MainWindow._resolve_share_media` attaches XEP-0385 SIMS metadata
  (so clients build a preview) — the original message's stored media dict
  (name/size/media-type/width/height/hashes) looked up by URL
  (`ChatWindow.media_for_url` / `ChatWidget.media_for_url`), else the media
  cache (`MediaCache.info`), else a URL-only descriptor — and `_send_share`
  passes it as `media=` to `send_message`/`send_muc_message`. The per-message
  menu's "Forward" entry forwards the whole message (`[time] sender: text`)
  through the same dialog, and the QTextBrowser fallback adds «Поделиться» to
  its standard menu.
- **Copy to clipboard** — the vCard dialog shows an icon-only copy button
  right beside the JID address (`copy.svg`, tooltip "Copy XMPP address")
  copying `xmpp:<jid>`; a room card adds `?join`, a participant card does not.
  The conference roster context menu ("Copy conference address") copies
  `xmpp:<jid>?join`. The vCard field values are selectable; «Сайт» is a link
  opening the browser and «Email» a `mailto:` link opening the mail client.
- **Photo** — clicking the vCard header photo (or Enter while focused) opens
  the original cached image in `MediaViewer` with zoom/pan and «Сохранить…»;
  local photos hide Copy link/Share because there is no shareable URL.

## 15. i18n System (`i18n/`)

### 15.1 Format

Python modules with `STRINGS` dict:

```python
# stanza_im/i18n/en.py
STRINGS = {
    "status_online": "Online",
    "login_connect": "Connect",
    ...
}
```

### 15.2 Usage

```python
from stanza_im.i18n import tr
label.setText(tr("status_online"))
error.setText(tr("error_nickname_conflict"))
```

Auto-detects language from `LANG` env var. Packaged core languages are
`en`, `ru` and `uk`; a missing/invalid module falls back to English.

Plugins keep their own strings in `stanza_im/plugins/<id>/strings/<lang>.py`
(`STRINGS = {...}`); `i18n.load()` merges all of them into the active dictionary
(the core dictionary wins on a collision), so plugin UI and the plugin manager
(category/name/description, declared by the plugin) use the shared `tr()`.

## 16. Resources

Copied from original Jabbim `resources/`:

| Resource | Count | Reusable |
|----------|-------|----------|
| Status icons (16/32/48) | ~300 PNG | Yes, as-is |
| Action icons (16/22) | ~30 PNG | Yes, as-is |
| Category icons (16/32) | ~15 PNG | Yes, as-is |
| App icons + SVG | ~10 files | Yes |
| Emoticons (39 × 2 sizes) | 78 PNG + cfg | Yes |
| Mood icons | 61 PNG + cfg | Yes |
| Activity icons | 78 PNG + cfg | Yes |
| Sound packs (3 × 9 WAV) | 27 WAV | Yes |
| Chat skins (minimal-mod, candy) | HTML/CSS | Yes, directly |
| CSS variants | 54 CSS | Yes, directly |
| QSS themes | 8 themes | Needs Qt6 syntax update |

## 17. Phase 2 Features (planned)

- PEP (User Tune, User Mood, User Activity publication)
- Privacy Lists
- Metacontacts
- File transfer (SI + IBB) and use of the discovered XEP-0065 proxy / STUN-TURN
  for p2p transfers and calls
- Plugin system (convention-based discovery)
- Embedded chat mode (splitter in main window)

Implemented since the original spec: vCard viewing/editing, ad-hoc commands,
service discovery (browser), bookmarks management, MAM (XEP-0313),
preferences dialog, search/registration dialogs, HTTP Upload (XEP-0363),
message replies/corrections, displayed synchronization, media previews,
connection/TLS/STARTTLS/proxy settings, stream management (XEP-0198) and
client state indication (XEP-0352).
