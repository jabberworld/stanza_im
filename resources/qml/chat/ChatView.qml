import QtQuick 2.15
import QtQuick.Controls 2.15

Rectangle {
    id: root
    color: backgroundColor
    focus: true

    property color backgroundColor: "#ffffff"
    property color textColor: "#333333"
    property color mutedColor: "#888888"
    // Explicit selection colours so the lazy TextEdit highlight is visible
    // regardless of the desktop palette/theme.
    property color textSelectionColor: "#663399ff"
    property color incomingColor: "#333333"
    property color outgoingColor: "#0066cc"
    property color statusColor: "#888888"
    property color highlightColor: "#e53935"
    property color unreadColor: "#1d4ed8"
    property string fontFamily: ""
    property int fontSize: 16
    property string bodyFontFamily: fontFamily
    property int bodyFontSize: fontSize
    property string senderFontFamily: "Helvetica"
    property int senderFontSize: 11
    property string timeFontFamily: "Helvetica"
    property int timeFontSize: 9
    property string emojiFontFamily: ""
    property int avatarRadius: 20
    property bool notesEnabled: false
    property bool debugImages: false
    property bool debugBottom: false
    property bool mentionSenders: false
    property int unseenCount: 0
    property int mentionCount: 0
    property int reactionCount: 0
    // One reaction row is reserved under every message content, so adding or
    // removing chips never changes the delegate height or shifts the chat.
    readonly property real reactionSlotHeight: 20
    readonly property int reactionChipLimit: 6
    property string unreadLabel: "Unread messages"
    property string deliveredLabel: "Delivered"
    property string reactionMoreTooltip: ""
    // Fixed right gutter for outgoing receipt marks (eye + check + spacing
    // 4 + a 10 px gap before the wrapped body).  Reserved before the marks
    // appear so delivered/read updates never reflow the message text.
    readonly property real receiptGutterWidth: Math.ceil(
        receiptEyeMetrics.implicitWidth
        + receiptCheckMetrics.implicitWidth + 14)
    readonly property real receiptGlyphHeight: Math.max(1,
        Math.max(receiptEyeMetrics.implicitHeight,
                 receiptCheckMetrics.implicitHeight))
    // Reserve the width of a full date+time stamp with wide digits so today's
    // shorter HH:MM:SS timestamp keeps the action slot at the same indent as
    // older dated messages (the WebEngine skin reserves 21ch likewise).
    readonly property real timeReserveWidth: Math.max(1,
        Math.ceil(timeReserveMetrics.implicitWidth))
    property string mediaPlaceholder: ""
    property string chatKey: ""
    // Persistent inline-audio playback owned by this shared scene.  The
    // MediaPlayer itself lives in InlineAudioEngine.qml behind a lazy Loader
    // so QtMultimedia is imported only after the first audio play and survives
    // ListView model replacements/tab switches.
    property string inlineAudioUrl: ""
    property string inlineAudioTitle: ""
    property string inlineAudioRef: ""
    property string inlineAudioOwner: ""
    property bool inlineAudioActive: false
    property var inlineAudioEngine: null
    readonly property bool inlineAudioPlaying: !!inlineAudioActive
        && !!inlineAudioEngine && inlineAudioEngine.playing
    readonly property real inlineAudioPosition: inlineAudioEngine
        ? inlineAudioEngine.position : 0
    readonly property real inlineAudioDuration: inlineAudioEngine
        ? inlineAudioEngine.duration : 0
    readonly property real inlineAudioVolume: inlineAudioEngine
        ? inlineAudioEngine.volume : 0
    property string highlightRef: ""
    property string typingText: ""
    property real typingHeight: root.typingText && typingMetrics
        ? Math.ceil(typingMetrics.implicitHeight) + 8 : 0
    property bool scrollSuspended: false
    property bool anchorRestorePending: false
    property bool bottomLocked: false
    property bool viewActive: true
    property real lastItemBottomPx: 0
    property bool lastItemReady: false
    property real scrollBarSize: 1
    property real scrollBarPosition: 0
    // 120-unit mouse notch -> 90 px, about three message rows.
    property real wheelScrollFactor: 0.75
    property real _scrollExtent: 0
    property real _lastUserScrollAt: 0
    property string _unreadMarkerKey: ""
    property real _unreadMarkerTop: -1
    property real _unreadMarkerBottom: -1
    property bool _unreadMarkerPassed: false
    property real _bottomPad: 0
    property real scrollFraction: root._scrollFraction()
    property bool _stickBottom: false
    property bool atBottom: false
    property bool scrolledUp: !atBottom
    property int firstVisibleIndex: list.indexAt(1, list.contentY)
    property int lastVisibleIndex: {
        if (!list || list.count <= 0)
            return -1
        // ListView.contentHeight can underestimate the real end after rows
        // grow (avatars/reactions/media).  Use the effective range, which is
        // capped by the real last delegate when it is ready.
        var bottom = root._rangeBottom()
        var y = Math.max(0, Math.min(bottom - 1,
            list.contentY + list.height - 1))
        var index = list.indexAt(1, y)
        if (index < 0 && y > 0)
            index = list.indexAt(1, y - 1)
        if (index < 0 && root.lastItemReady
                && root.lastItemBottomPx > 0
                && y >= root.lastItemBottomPx - 2)
            return list.count - 1
        return index
    }

    property bool _nearTopHit: false
    property bool _bottomHit: false
    property bool _bottomUserRequested: false
    property bool _programmatic: false
    property bool _pinning: false
    property bool _followPending: false
    property bool _padChanging: false
    property bool _bottomRevalidatePending: false
    property string _pendingPinTrigger: ""
    property real _lastContentY: 0
    property bool _modelReplacing: false
    property int _modelReplaceToken: 0
    property real _modelReplaceHeight: -1
    property int _modelReplaceStable: 0
    property bool _pendingBottom: false
    property real _pendingFraction: -1
    property int _pendingPreserveIndex: -1
    property real _pendingPreserveOffset: 0
    property int _pendingJumpIndex: -1
    property bool _pendingJumpCenter: true
    property bool _jumpInFlight: false
    property int _preserveToken: 0
    property int _jumpToken: 0
    property int _bottomSettleToken: 0
    property real _settleStarted: 0
    property string _settleTrigger: "auto"
    property string _lastVisibleJson: ""
    property bool selectionActive: false
    property var selectionSegments: ["sender", "time", "quote", "body"]
    property int selectionAnchorIndex: -1
    property string selectionAnchorSegment: "body"
    property int selectionAnchorPos: 0
    property int selectionFocusIndex: -1
    property string selectionFocusSegment: "body"
    property int selectionFocusPos: 0
    property bool selectionMoved: false
    property real selectionPressX: 0
    property real selectionPressY: 0
    property int selectionPendingIndex: -1
    property string selectionPendingSegment: "body"
    property real selectionPendingX: 0
    property real selectionPendingY: 0
    property int multiClickInterval: 400
    property int multiClickDistance: 6
    property int _clickCount: 0
    property real _lastClickAt: -100000
    property int _lastClickIndex: -1
    property string _lastClickSegment: ""
    property real _lastClickX: 0
    property real _lastClickY: 0
    property int _activeMultiClick: 0
    property bool _multiSelectPending: false
    property string _multiSelectKind: "word"
    property int _multiSelectIndex: -1
    property string _multiSelectSegment: "body"
    property real _multiSelectX: 0
    property real _multiSelectY: 0
    property var _wordRegexp: null
    property int listCount: list ? list.count : 0
    property real listContentHeight: list ? list.contentHeight : 0
    property int cacheBufferPx: list ? list.cacheBuffer : 0
    property bool reuseItemsEnabled: list ? list.reuseItems : false
    property int materializeLimit: 2000
    property int materializeBuffer: 1000000
    property color actionBgColor: "#ececec"
    property color actionHoverColor: "#d5d5d5"
    property color actionFgColor: "#555555"
    property int actionFontSize: 10
    property int actionWidth: 17
    property int actionHeight: 14
    property int actionBarHeight: 16
    property int actionSlotWidth: 95
    property color separatorColor: "#cccccc"
    property bool selectionDragging: false
    property int _pressIndex: -1
    property string _pressSegment: "body"
    property bool _dragStarted: false
    property bool _dragReleasePending: false
    property real _dragContentX: 0
    property real _dragContentY: 0
    property int fabSize: 48
    property string actionReactLabel: "React"
    property string actionReplyLabel: "Reply"
    property string actionEditLabel: "Edit"
    property string actionDeleteLabel: "Delete"
    property string actionModerateLabel: "Moderation"
    property string actionMenuLabel: "Menu"

    function _lastDelegate() {
        if (!list || list.count <= 0)
            return null
        return list.itemAtIndex(list.count - 1)
    }

    function _lastItemBottom() {
        if (root._modelReplacing)
            return 0
        var item = root._lastDelegate()
        return item ? Math.max(0, item.y + item.height) : 0
    }

    function _refreshAtBottom() {
        if (!root)
            return
        var value = root._atBottom()
        if (root.atBottom !== value)
            root.atBottom = value
    }

    function _scrollFraction() {
        if (!list)
            return 1
        var bottom = root._scrollExtent > 0
            ? root._scrollExtent : list.contentHeight
        if (bottom <= list.height)
            return 1
        return Math.max(0, Math.min(1,
            list.contentY / Math.max(1, bottom - list.height)))
    }

    function _syncUnreadMarker(key, active, yPos, labelHeight) {
        var markerKey = String(key || "")
        if (!active) {
            if (root._unreadMarkerKey === markerKey) {
                root._unreadMarkerKey = ""
                root._unreadMarkerTop = -1
                root._unreadMarkerBottom = -1
                root._unreadMarkerPassed = false
            }
            return
        }
        if (root._unreadMarkerKey !== markerKey) {
            root._unreadMarkerKey = markerKey
            root._unreadMarkerPassed = false
        }
        root._unreadMarkerTop = Number(yPos) || 0
        root._unreadMarkerBottom = root._unreadMarkerTop
            + Math.max(1, (Number(labelHeight) || 0) / 2)
    }

    function _checkUnreadDividerPassed() {
        if (!list || root._unreadMarkerTop < 0 || root._unreadMarkerPassed)
            return
        if (!root.visible || !root.viewActive || root._modelReplacing
                || root._programmatic || root._pinning
                || root.scrollSuspended || root.anchorRestorePending)
            return
        if (Date.now() - root._lastUserScrollAt > 600)
            return
        if (root._unreadMarkerBottom < list.contentY - 0.5) {
            root._unreadMarkerPassed = true
            chatBridge.dividerPassed()
        }
    }

    function _atBottom() {
        if (!list || list.count <= 0)
            return true
        if (root._stickBottom)
            return true
        return root.atRealBottom()
    }

    function beginModelReplace() {
        root._modelReplaceToken += 1
        root._modelReplacing = true
        root._modelReplaceHeight = -1
        root._modelReplaceStable = 0
        root._pendingBottom = false
        root._pendingFraction = -1
        root._pendingPreserveIndex = -1
        root._pendingPreserveOffset = 0
        root._pendingJumpIndex = -1
        root._pendingJumpCenter = true
        root._jumpInFlight = false
        root._scrollExtent = 0
        root._bottomPad = 0
        root.lastItemBottomPx = 0
        root.lastItemReady = false
        root.scrollBarSize = 1
        root.scrollBarPosition = 0
        root._stickBottom = false
        root._bottomHit = false
        root._followPending = false
        root._pinning = false
        root._padChanging = false
        root._bottomRevalidatePending = false
        root._pendingPinTrigger = ""
        pinTimer.stop()
        root._programmatic = true
        root._lastContentY = 0
        root._nearTopHit = false
        root._bottomUserRequested = false
        if (list)
            list.contentY = 0
    }

    function finishModelReplace() {
        root._settleModelReplace(root._modelReplaceToken, 0)
    }

    function finishModelReplacePreserve(index, offset) {
        root._pendingPreserveIndex = Number(index)
        root._pendingPreserveOffset = Number(offset) || 0
        root.finishModelReplace()
    }

    function _settleModelReplace(token, attempt) {
        Qt.callLater(function() {
            if (!root || token !== root._modelReplaceToken || !list)
                return
            if (list.count > 0) {
                list.forceLayout()
                var height = Math.max(0, list.contentHeight)
                if (Math.abs(height - root._modelReplaceHeight) <= 0.5)
                    root._modelReplaceStable += 1
                else
                    root._modelReplaceStable = 0
                root._modelReplaceHeight = height
                // ListView publishes the new estimate over the next layout
                // turns.  Wait for two equal measurements instead of taking
                // the first (usually still the previous chat's) height.
                if ((height <= 0 || root._modelReplaceStable < 1)
                        && attempt < 12) {
                    root._settleModelReplace(token, attempt + 1)
                    return
                }
            }
            root._modelReplacing = false
            root._programmatic = false
            root._scrollExtent = Math.max(0, list.contentHeight)
            root._updateScrollMetrics()
            if (list.contentY > root._maxScrollY())
                list.contentY = root._maxScrollY()
            root._lastContentY = list.contentY
            var pendingBottom = root._pendingBottom
            var pendingFraction = root._pendingFraction
            var pendingPreserve = root._pendingPreserveIndex
            var pendingOffset = root._pendingPreserveOffset
            var pendingJump = root._pendingJumpIndex
            var pendingJumpCenter = root._pendingJumpCenter
            root._pendingBottom = false
            root._pendingFraction = -1
            root._pendingPreserveIndex = -1
            root._pendingPreserveOffset = 0
            root._pendingJumpIndex = -1
            root._pendingJumpCenter = true
            if (pendingBottom) {
                root.scrollToBottom()
            } else if (pendingJump >= 0) {
                root.scrollToIndex(pendingJump, pendingJumpCenter)
            } else if (pendingFraction >= 0) {
                root.scrollToFraction(pendingFraction)
            } else if (pendingPreserve >= 0) {
                root.preserveAtIndex(pendingPreserve, pendingOffset)
            } else {
                root.sendVisibleRefsNow()
            }
        })
    }

    function _rangeBottom() {
        if (!list)
            return 0
        if (root.lastItemReady && !root._modelReplacing
                && root.lastItemBottomPx > 0)
            return root.lastItemBottomPx + root.typingHeight
        var extent = root._scrollExtent > 0
            ? root._scrollExtent : list.contentHeight
        return extent
    }

    function _maxScrollY() {
        if (!list)
            return 0
        return Math.max(0, root._rangeBottom() - list.height)
    }

    function _scrollToY(target) {
        if (!list)
            return
        list.contentY = Math.max(0, Math.min(
            root._maxScrollY(), Number(target) || 0))
    }

    function _clampScrollY() {
        if (!list)
            return
        if (list.contentY < 0)
            list.contentY = 0
        else if (list.contentY > root._maxScrollY())
            list.contentY = root._maxScrollY()
    }

    function _acceptScrollExtent(force) {
        if (!list)
            return
        // A virtualized contentHeight estimate must never shrink the range
        // below the real last delegate.  ListView can underestimate its
        // contentHeight after a prepend or a variable-height delegate update,
        // while the last item still extends past that estimate.
        var height = Math.max(0, list.contentHeight)
        var actual = root._lastItemBottom()
        var actualValid = actual > 0 && actual >= list.contentY - 0.5
        var actualTail = actualValid
            ? actual + Math.max(0, root.typingHeight) : 0
        var grow = Math.max(height, actualTail)
        if (!force && !root._pinning && !root._padChanging
                && actualValid && actualTail < height - 0.5) {
            // The final delegate is materialized and ends above the reported
            // contentHeight.  A stale footer pad or an inflated estimate would
            // otherwise leave an empty strip below the newest message.
            root._scrollExtent = actualTail
            root._bottomPad = 0
            root._clampScrollY()
        } else if (!force && actualValid && root.lastVisibleIndex >= list.count - 1) {
            // The final delegate is materialized.  Trust its real bottom over
            // a stale/inflated ListView contentHeight (which otherwise leaves
            // the scrollbar in the middle and lets the wheel bounce).
            root._scrollExtent = actualTail
        } else if (force || root._scrollExtent <= 0) {
            root._scrollExtent = height
        } else if (list.count <= root.materializeLimit
                   && height < root._scrollExtent - 0.5
                   && (!actualValid || actualTail <= height + 0.5)) {
            root._scrollExtent = height
            root._bottomPad = 0
            root._clampScrollY()
        } else if (grow > root._scrollExtent + 0.5
                   && ((actualValid && actualTail > root._scrollExtent + 0.5)
                       || height > root._scrollExtent + 24)) {
            root._scrollExtent = grow
        }
        root._updateScrollMetrics()
    }

    function _triggerNearTop(source) {
        if (!list || root._nearTopHit || root.scrollSuspended)
            return
        if (root.debugBottom)
            chatBridge.nearLog((source || "user") + " y=" + list.contentY)
        root._nearTopHit = true
        chatBridge.nearTopReached()
    }

    function rearmNearTop() {
        root._nearTopHit = false
    }

    function _updateScrollMetrics() {
        var bottom = root._lastItemBottom()
        // A delegate ending above the viewport is stale after a prepend:
        // contentHeight already includes the older rows, but ListView has not
        // repositioned the old last delegate yet.  Do not let that value claim
        // the real bottom or suppress the next settle.
        root.lastItemReady = bottom > 0 && bottom >= list.contentY - 0.5
        // lastItemBottomPx feeds both bottom detection and the effective
        // range cap; _scrollExtent keeps the thumb stable while ListView
        // re-estimates not-yet-realised delegates during scrolling.
        root.lastItemBottomPx = bottom > 0 ? bottom : 0
        if (root.lastItemReady && !root._modelReplacing && bottom > 0) {
            var grown = bottom + Math.max(0, root.typingHeight)
            if (grown > root._scrollExtent + 0.5)
                root._scrollExtent = grown
        }
        var rangeBottom = root._rangeBottom()
        var view = Math.max(1, list.height)
        if (rangeBottom > view) {
            root.scrollBarSize = Math.max(0.04,
                Math.min(1, view / rangeBottom))
            var range = Math.max(1, rangeBottom - view)
            root.scrollBarPosition = Math.max(0, Math.min(
                1, list.contentY / range))
        } else {
            root.scrollBarSize = 1
            root.scrollBarPosition = 0
        }
        root._refreshAtBottom()
    }

    function atRealBottom() {
        if (!list || list.count <= 0)
            return false
        // A viewport above the last model row is never at the bottom, even
        // when an underestimated extent/contentHeight says otherwise.
        if (root.lastVisibleIndex >= 0
                && root.lastVisibleIndex < list.count - 1)
            return false
        var extent = root._rangeBottom()
        if (extent <= list.height)
            return true
        var tail = root.lastItemBottomPx + Math.max(0, root.typingHeight)
        if (root.lastItemReady && root.lastItemBottomPx > 0
                && tail <= extent + 0.5)
            return Math.abs(list.contentY + list.height - tail) <= 2
        return list.contentY + list.height >= extent - 2
    }

    function reportBottomIfAtEnd() {
        if (!list || list.count <= 0)
            return
        if (root.anchorRestorePending || root.scrollSuspended
                || root.bottomLocked)
            return
        if (!root._bottomUserRequested)
            return
        root._updateScrollMetrics()
        if (!root.atRealBottom() || !root.lastItemReady
                || root.lastItemBottomPx < list.contentY - 0.5
                || root.lastItemBottomPx > list.contentY + list.height + 2
                || (root.lastVisibleIndex >= 0
                    && root.lastVisibleIndex < list.count - 1)) {
            root._bottomHit = false
            return
        }
        root._stickBottom = true
        root._refreshAtBottom()
        if (root._bottomHit)
            return
        root._bottomHit = true
        if (root.debugImages)
            console.log("QMLBOTTOM contentY=" + list.contentY
                + " height=" + list.height
                + " last=" + root.lastItemBottomPx
                + " ready=" + root.lastItemReady
                + " anchor=" + root.anchorRestorePending
                + " suspended=" + root.scrollSuspended
                + " locked=" + root.bottomLocked)
        chatBridge.atBottom()
    }

    onTypingHeightChanged: {
        if (!list || root._modelReplacing)
            return
        root._updateScrollMetrics()
        if (root._stickBottom && !root._pinning && !root._padChanging
                && !root.anchorRestorePending && !root.scrollSuspended) {
            root._schedulePin("typing")
        } else if (root._scrollExtent > 0) {
            root._acceptScrollExtent(false)
            root._clampScrollY()
        }
        root.sendVisibleRefs()
    }

    function _settleBottom(token, attempt) {
        if (token !== root._bottomSettleToken)
            return
        if (!root._stickBottom || !list || list.count <= 0) {
            root._pinning = false
            root._followPending = false
            root._padChanging = false
            return
        }
        list.forceLayout()
        var item = root._lastDelegate()
        if (!item) {
            var approx = Math.max(0, list.contentHeight - list.height)
            if (Math.abs(list.contentY - approx) > 0.5)
                list.contentY = approx
            list.positionViewAtEnd()
            root._updateScrollMetrics()
            if (attempt < 12) {
                Qt.callLater(function() {
                    root._settleBottom(token, attempt + 1)
                })
            } else {
                root._pinning = false
                root._padChanging = false
                if (root._followPending && root._stickBottom) {
                    root._followPending = false
                    root._schedulePin("follow")
                }
            }
            return
        }
        if (item.y + item.height < list.contentY - 0.5) {
            // A prepended history page can leave the old last delegate above
            // the viewport while contentHeight already includes the new rows.
            // Force the real tail into view before using its geometry.
            list.positionViewAtEnd()
            list.forceLayout()
            item = root._lastDelegate()
            if (!item || item.y + item.height < list.contentY - 0.5) {
                root._updateScrollMetrics()
                if (attempt < 12) {
                    Qt.callLater(function() {
                        root._settleBottom(token, attempt + 1)
                    })
                    return
                }
                if (!item) {
                    root._pinning = false
                    root._padChanging = false
                    root._followPending = false
                    return
                }
            }
        }
        var needed = item.y + item.height
        // A model swap that did not reset ListView can leave the last
        // delegate stacked at the top (or at a negative y).  Never accept
        // that geometry as the tail: the bogus extent would make the view
        // claim it is at the bottom (clearing unread) while rows are blank.
        var invalidGeometry = needed <= 0.5
            || (list.count > 1 && item.y < 0.5
                && list.contentHeight > needed + 1)
        if (invalidGeometry) {
            if (root.debugBottom)
                chatBridge.settleLog("invalid token=" + token
                    + " attempt=" + attempt + " itemY=" + item.y
                    + " needed=" + needed + " h=" + list.contentHeight
                    + " count=" + list.count)
            if (attempt < 12) {
                list.positionViewAtEnd()
                list.forceLayout()
                Qt.callLater(function() {
                    root._settleBottom(token, attempt + 1)
                })
                return
            }
            root._pinning = false
            root._padChanging = false
            root._followPending = false
            root._stickBottom = false
            root._bottomUserRequested = false
            return
        }
        // The first pad estimate is based on the old contentHeight; changing
        // it can make ListView re-estimate the unrendered rows.  Converge a
        // few times instead of leaving a large blank footer below the last
        // message (which also leaves the scrollbar in the middle).
        var typing = Math.max(0, root.typingHeight)
        var padPass = 0
        while (padPass < 4) {
            var base = Math.max(0,
                list.contentHeight - root._bottomPad - typing)
            var extra = Math.max(0, needed - base)
            if (Math.abs(root._bottomPad - extra) <= 0.5)
                break
            if (root.debugBottom)
                chatBridge.settleLog("pad token=" + token
                    + " attempt=" + attempt + " pass=" + padPass
                    + " h=" + list.contentHeight
                    + " pad=" + root._bottomPad + " base=" + base
                    + " needed=" + needed + " extra=" + extra)
            root._padChanging = true
            root._bottomPad = extra
            list.forceLayout()
            item = root._lastDelegate() || item
            needed = item.y + item.height
            padPass++
        }
        var tail = needed + typing
        var maxY = Math.max(0, list.contentHeight - list.height)
        var target = Math.max(0, Math.min(maxY, tail - list.height))
        if (Math.abs(list.contentY - target) > 0.5)
            list.contentY = target
        root._updateScrollMetrics()
        if (root.lastItemReady
                && Math.abs(root.lastItemBottomPx - needed) <= 2) {
            // contentHeight may still carry phantom space after an
            // over-estimate; the real tail (plus any typing footer) is the
            // scroll range.
            root._scrollExtent = Math.max(0, tail)
            root._updateScrollMetrics()
        }
        var atEnd = list.contentY + list.height >= tail - 2
        if ((!atEnd || Math.abs(root.lastItemBottomPx - needed) > 0.5)
                && attempt < 12) {
            Qt.callLater(function() {
                root._settleBottom(token, attempt + 1)
            })
            return
        }
        root._pinning = false
        root._padChanging = false
        if (root.debugBottom)
            chatBridge.settleLog("end token=" + token
                + " attempt=" + attempt + " h=" + list.contentHeight
                + " pad=" + root._bottomPad + " needed=" + needed
                + " y=" + list.contentY + " atEnd=" + atEnd
                + " elapsed=" + Math.round(Date.now() - root._settleStarted)
                + "ms trigger=" + root._settleTrigger)
        root.reportBottomIfAtEnd()
        root._refreshAtBottom()
        if (root._followPending && root._stickBottom) {
            root._followPending = false
            root._schedulePin("follow")
        }
    }

    function _schedulePin(trigger) {
        if (!root._stickBottom || !list || list.count <= 0)
            return
        if (root.anchorRestorePending || root.scrollSuspended
                || root.bottomLocked || root._modelReplacing)
            return
        root._pendingPinTrigger = trigger || "auto"
        if (!pinTimer.running)
            pinTimer.restart()
    }

    function _flushPendingPin() {
        var trigger = root._pendingPinTrigger || "auto"
        root._pendingPinTrigger = ""
        if (!root._stickBottom || !list || list.count <= 0)
            return
        if (root.anchorRestorePending || root.scrollSuspended
                || root.bottomLocked || root._modelReplacing)
            return
        if (trigger === "content-height") {
            root._pinBottom("content-height")
        } else {
            root._pinBottom(trigger)
        }
    }

    function _scrollToLastItem(trigger) {
        if (!list || list.count <= 0)
            return 0
        pinTimer.stop()
        root._pendingPinTrigger = ""
        root._settleTrigger = trigger || "auto"
        root._settleStarted = Date.now()
        root._bottomSettleToken += 1
        var token = root._bottomSettleToken
        root._pinning = true
        root._padChanging = false
        list.positionViewAtEnd()
        root._settleBottom(token, 0)
        return token
    }

    function _pinBottom(trigger) {
        if (!root._stickBottom || list.count === 0) {
            root._followPending = false
            return
        }
        if (root.anchorRestorePending || root.scrollSuspended
                || root.bottomLocked) {
            root._followPending = false
            return
        }
        if (root._padChanging) {
            root._followPending = true
            return
        }
        if (root._pinning) {
            root._followPending = true
            return
        }
        root._followPending = false
        var reason = trigger || "auto"
        if (reason === "content-height" && root.atRealBottom()) {
            root.reportBottomIfAtEnd()
            return
        }
        root._scrollToLastItem(reason)
    }

    function scrollToBottom() {
        if (list.count === 0)
            return
        if (root._modelReplacing) {
            root._pendingBottom = true
            root._pendingFraction = -1
            root._stickBottom = true
            root._bottomUserRequested = true
            root._bottomHit = false
            root._followPending = false
            root._programmatic = true
            return
        }
        if (root.anchorRestorePending || root.scrollSuspended
                || root.bottomLocked)
            return
        root._preserveToken += 1
        chatBridge.preserveDone()
        root._jumpToken += 1
        root._stickBottom = true
        root._bottomUserRequested = true
        root._bottomHit = false
        root._followPending = false
        root._programmatic = true
        var token = root._scrollToLastItem("explicit")
        Qt.callLater(function() {
            if (!root)
                return
            if (token === root._bottomSettleToken)
                root.reportBottomIfAtEnd()
            root._programmatic = false
            root.sendVisibleRefsNow()
        })
    }

    function scrollToFraction(fraction) {
        var f = Math.max(0, Math.min(1, Number(fraction) || 0))
        if (root._modelReplacing) {
            root._pendingFraction = f
            root._pendingBottom = false
            root._stickBottom = false
            root._followPending = false
            root._programmatic = true
            return
        }
        root._preserveToken += 1
        chatBridge.preserveDone()
        root._stickBottom = false
        root._followPending = false
        root._programmatic = true
        root._scrollToY(f * root._maxScrollY())
        root._updateScrollMetrics()
        Qt.callLater(function() {
            root._programmatic = false
            root.sendVisibleRefsNow()
        })
    }

    function _acceptedPreserve(token) {
        if (token !== root._preserveToken)
            return
        root._programmatic = false
        root._updateScrollMetrics()
        if (root._nearTopHit) {
            if (root.debugBottom)
                chatBridge.nearLog("rearm y=" + list.contentY
                    + " after preserve")
            root._nearTopHit = false
        }
        root.sendVisibleRefsNow()
        chatBridge.preserveDone()
    }

    function _applyPreserveOffset(offset) {
        var extra = Number(offset) || 0
        if (!extra || !list)
            return
        root._scrollToY(list.contentY + extra)
    }

    function preserveAtIndex(index, offset) {
        var target = Number(index)
        if (isNaN(target) || target < 0)
            return
        var extra = Number(offset) || 0
        var token = ++root._preserveToken
        var beforeY = list.contentY
        var beforeHeight = list.contentHeight
        root._stickBottom = false
        root._followPending = false
        root._programmatic = true
        list.forceLayout()
        list.positionViewAtIndex(target, ListView.Beginning)
        root._clampScrollY()
        Qt.callLater(function() {
            if (!root || token !== root._preserveToken || !list)
                return
            list.forceLayout()
            list.positionViewAtIndex(target, ListView.Beginning)
            root._clampScrollY()
            // If the requested anchor is not visible and we are still at the
            // very top, the asynchronous layout has not applied the position
            // yet.  Let the next turn try once more instead of accepting the
            // stale contentY (which used to reset the whole history window).
            if (target > 0 && list.contentY <= 0.5) {
                Qt.callLater(function() {
                    if (!root || token !== root._preserveToken || !list)
                        return
                    list.forceLayout()
                    list.positionViewAtIndex(target, ListView.Beginning)
                    root._clampScrollY()
                    if (list.contentY <= 0.5) {
                        // Last-resort fallback for a virtualized list: keep the
                        // old reading point displaced by the inserted height.
                        root._scrollToY(beforeY + Math.max(
                            0, list.contentHeight - beforeHeight))
                    }
                    root._applyPreserveOffset(extra)
                    root._acceptedPreserve(token)
                })
                return
            }
            root._applyPreserveOffset(extra)
            root._programmatic = false
            root._updateScrollMetrics()
            if (root.debugBottom)
                chatBridge.nearLog("preserve target=" + target
                    + " y=" + list.contentY + " h=" + list.contentHeight)
            if (root._nearTopHit) {
                if (root.debugBottom)
                    chatBridge.nearLog("rearm y=" + list.contentY
                        + " after preserve")
                root._nearTopHit = false
            }
            root._acceptedPreserve(token)
        })
    }

    function scrollAnchor() {
        if (!list || list.count <= 0)
            return ["", 0]
        var index = list.indexAt(1, list.contentY)
        if (index < 0)
            index = 0
        if (index >= list.count)
            index = list.count - 1
        if (index < 0)
            return ["", 0]
        var item = list.itemAtIndex(index)
        var offset = item ? Math.max(0, list.contentY - item.y) : 0
        return [String(chatModel.refAt(index) || ""), offset]
    }

    function scrollToAnchor(index, offset) {
        var target = Number(index)
        if (isNaN(target) || target < 0)
            return
        var extra = Number(offset) || 0
        if (root._modelReplacing) {
            root._pendingPreserveIndex = target
            root._pendingPreserveOffset = extra
            return
        }
        root.preserveAtIndex(target, extra)
    }

    function preserveAfterPrepend(count, firstIndex) {
        root.preserveAtIndex(Math.max(0, Number(firstIndex) + Number(count)))
    }

    function scrollToIndex(index, center) {
        var i = Number(index)
        if (isNaN(i) || i < 0)
            return
        var centered = center === undefined ? true : !!center
        root._preserveToken += 1
        chatBridge.preserveDone()
        root._jumpToken += 1
        root._stickBottom = false
        root._bottomHit = false
        root._refreshAtBottom()
        if (root._modelReplacing) {
            root._pendingJumpIndex = i
            root._pendingJumpCenter = centered
            root._jumpInFlight = true
            return
        }
        root._pendingJumpIndex = -1
        root._pendingJumpCenter = true
        if (i >= list.count) {
            root._jumpInFlight = false
            root.scrollToBottom()
            return
        }
        var token = root._jumpToken
        center = centered
        root._jumpInFlight = true
        root._programmatic = true
        list.forceLayout()
        list.positionViewAtIndex(i, center ? ListView.Center : ListView.Beginning)
        root._clampScrollY()
        Qt.callLater(function() {
            if (!root || token !== root._jumpToken || !list)
                return
            list.forceLayout()
            list.positionViewAtIndex(
                i, center ? ListView.Center : ListView.Beginning)
            root._clampScrollY()
            root._updateScrollMetrics()
            root._programmatic = false
            root._jumpInFlight = false
            root._lastContentY = list.contentY
            root.sendVisibleRefsNow()
        })
    }

    function _collectVisibleRefs() {
        var refs = []
        var first = list.indexAt(1, list.contentY)
        if (first < 0)
            first = 0
        for (var i = first; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (!item)
                continue
            var top = item.y
            if (top >= list.contentY + list.height)
                break
            if (top + item.height > list.contentY)
                refs.push(chatModel.refAt(i))
        }
        return refs
    }

    function sendVisibleRefs() {
        if (!root.visible || !root.viewActive)
            return
        visibleTimer.restart()
    }

    function sendVisibleRefsNow() {
        visibleTimer.stop()
        if (!root.visible || !root.viewActive
                || root._modelReplacing || root._pendingJumpIndex >= 0
                || root._jumpInFlight)
            return
        var refs = _collectVisibleRefs()
        var encoded = JSON.stringify(refs)
        if (encoded !== root._lastVisibleJson || root.anchorRestorePending) {
            root._lastVisibleJson = encoded
            chatBridge.visibleRefs(encoded)
        }
    }

    function _mediaThumb(media) {
        if (!media)
            return ""
        return media.thumbnailFile || media.thumbnail || ""
    }

    function _mediaBox(media) {
        return _mediaBoxFor(media, 0)
    }

    function _mediaBoxFor(media, reserveWidth) {
        var w = Number(media && media.previewWidth) || 0
        var h = Number(media && media.previewHeight) || 0
        if (!(w > 0))
            w = 200
        if (!(h > 0))
            h = Math.max(1, Math.round(w * 0.6))
        var gutter = Math.max(0, Number(reserveWidth) || 0)
        var maxW = Math.max(80, root.width - 50 - gutter)
        var maxH = Math.max(80, root.height - 80)
        var scale = Math.min(1, maxW / w, maxH / h)
        return [Math.max(1, Math.round(w * scale)),
                Math.max(1, Math.round(h * scale))]
    }

    function _logImageError(tag, src) {
        if (!root.debugImages)
            return
        var value = String(src || "")
        console.log("QMLIMG[" + tag + "] error len=" + value.length
                    + " src=" + value.slice(0, 120))
    }

    function _segmentRank(segment) {
        var rank = root.selectionSegments.indexOf(segment)
        return rank < 0 ? 99 : rank
    }

    function _segmentText(index, segment) {
        return String(chatModel.segmentTextAt(index, segment))
    }

    function _segmentLength(index, segment) {
        var item = list.itemAtIndex(index)
        var editor = item && item.segmentEditor
            ? item.segmentEditor(segment) : null
        if (editor)
            return editor.length
        return root._segmentText(index, segment).length
    }

    function _visibleSelectionRange(pad) {
        if (!list || list.count <= 0)
            return [0, -1]
        var extra = Number(pad || 0)
        var top = Math.max(0, list.contentY - extra)
        var bottom = Math.min(Math.max(0, list.contentHeight - 1),
                              list.contentY + list.height + extra)
        var first = list.indexAt(1, top)
        var last = list.indexAt(1, bottom)
        if (first < 0)
            first = 0
        if (last < 0)
            last = first
        return [Math.max(0, first), Math.min(list.count - 1, last)]
    }

    function _selectionSegmentActive(index, segment) {
        if (!root.selectionActive)
            return false
        var firstIndex = root.selectionAnchorIndex
        var lastIndex = root.selectionFocusIndex
        if (firstIndex < 0 || lastIndex < 0)
            return false
        var firstSegment = root.selectionAnchorSegment
        var lastSegment = root.selectionFocusSegment
        var firstRank = root._segmentRank(firstSegment)
        var lastRank = root._segmentRank(lastSegment)
        if (lastIndex < firstIndex
                || (lastIndex === firstIndex && lastRank < firstRank)) {
            var swapIndex = firstIndex
            firstIndex = lastIndex
            lastIndex = swapIndex
            var swapRank = firstRank
            firstRank = lastRank
            lastRank = swapRank
        }
        if (index < firstIndex || index > lastIndex)
            return false
        var rank = root._segmentRank(segment)
        if (index === firstIndex && rank < firstRank)
            return false
        if (index === lastIndex && rank > lastRank)
            return false
        return true
    }

    function segmentContentPoint(index, segment, x, y) {
        var item = list ? list.itemAtIndex(index) : null
        var editor = item ? item.segmentEditor(segment) : null
        if (!editor)
            return [0, 0]
        var p = editor.mapToItem(list.contentItem, x, y)
        return [p.x, p.y]
    }

    function segmentViewPoint(index, segment, x, y) {
        var item = list ? list.itemAtIndex(index) : null
        var editor = item ? item.segmentEditor(segment) : null
        if (!editor)
            return [-1, -1]
        var p = editor.mapToItem(root, x, y)
        return [p.x, p.y]
    }

    function _selectionBounds() {
        var firstIndex = root.selectionAnchorIndex
        var firstSegment = root.selectionAnchorSegment
        var firstPos = root.selectionAnchorPos
        var lastIndex = root.selectionFocusIndex
        var lastSegment = root.selectionFocusSegment
        var lastPos = root.selectionFocusPos
        var firstRank = root._segmentRank(firstSegment)
        var lastRank = root._segmentRank(lastSegment)
        if (lastIndex < firstIndex
                || (lastIndex === firstIndex
                    && (lastRank < firstRank
                        || (lastRank === firstRank && lastPos < firstPos)))) {
            var swapIndex = firstIndex
            var swapSegment = firstSegment
            var swapPos = firstPos
            firstIndex = lastIndex
            firstSegment = lastSegment
            firstPos = lastPos
            lastIndex = swapIndex
            lastSegment = swapSegment
            lastPos = swapPos
        }
        return { firstIndex: firstIndex, firstSegment: firstSegment,
                 firstPos: firstPos, lastIndex: lastIndex,
                 lastSegment: lastSegment, lastPos: lastPos }
    }

    function _rangeForSegment(index, segment) {
        if (!root.selectionActive)
            return null
        var bounds = root._selectionBounds()
        if (index < bounds.firstIndex || index > bounds.lastIndex)
            return null
        var rank = root._segmentRank(segment)
        var firstRank = root._segmentRank(bounds.firstSegment)
        var lastRank = root._segmentRank(bounds.lastSegment)
        var length = root._segmentLength(index, segment)
        var start = 0
        var end = length
        if (index === bounds.firstIndex) {
            if (rank < firstRank)
                return null
            if (rank === firstRank)
                start = bounds.firstPos
        }
        if (index === bounds.lastIndex) {
            if (rank > lastRank)
                return null
            if (rank === lastRank)
                end = bounds.lastPos
        }
        if (start > end) {
            var swap = start
            start = end
            end = swap
        }
        return [Math.max(0, start), Math.min(length, end)]
    }

    function applySelectionToRow(item, index) {
        if (!item)
            return
        for (var s = 0; s < root.selectionSegments.length; s++) {
            var segment = root.selectionSegments[s]
            var editor = item.segmentEditor(segment)
            if (!editor)
                continue
            var range = root._rangeForSegment(index, segment)
            if (!range || range[1] <= range[0]) {
                editor.deselect()
                continue
            }
            editor.select(range[0], range[1])
        }
    }

    function applyVisibleSelection() {
        if (!root.selectionActive)
            return
        var bounds = root._selectionBounds()
        if (bounds.firstIndex < 0 || bounds.lastIndex < 0)
            return
        var range = root._visibleSelectionRange(1)
        var first = Math.max(range[0], bounds.firstIndex)
        var last = Math.min(range[1], bounds.lastIndex)
        for (var i = first; i <= last; i++) {
            var item = list.itemAtIndex(i)
            if (item)
                root.applySelectionToRow(item, i)
        }
    }

    function _resetSelectionData() {
        root._multiSelectPending = false
        root._multiSelectIndex = -1
        root._multiSelectSegment = "body"
        root._multiSelectX = 0
        root._multiSelectY = 0
        root.selectionMoved = false
        root.selectionAnchorIndex = -1
        root.selectionAnchorSegment = "body"
        root.selectionFocusIndex = -1
        root.selectionFocusSegment = "body"
        root.selectionAnchorPos = 0
        root.selectionFocusPos = 0
        root.selectionPendingIndex = -1
        root.selectionPendingSegment = "body"
        root.selectionPendingX = 0
        root.selectionPendingY = 0
    }

    function clearSelection() {
        root.selectionActive = false
        root._dragStarted = false
        root._dragReleasePending = false
        root._resetSelectionData()
    }

    function _isWordChar(ch) {
        if (!ch)
            return false
        if (root._wordRegexp === null) {
            try {
                root._wordRegexp = new RegExp("^[\\p{L}\\p{N}_]$", "u")
            } catch (e) {
                root._wordRegexp = /^[A-Za-z0-9_]$/
            }
        }
        if (root._wordRegexp.test(ch))
            return true
        var lower = ch.toLowerCase()
        var upper = ch.toUpperCase()
        if (lower !== upper)
            return true
        var code = ch.charCodeAt(0)
        return (code >= 0x3040 && code <= 0x30ff)
            || (code >= 0x3400 && code <= 0x9fff)
            || (code >= 0xac00 && code <= 0xd7af)
    }

    function wordRange(text, pos) {
        var value = String(text || "")
        var length = value.length
        if (length <= 0)
            return [0, 0]
        var p = Math.max(0, Math.min(length, Math.floor(Number(pos) || 0)))
        var index = p
        if (index >= length) {
            index = length - 1
        } else {
            var at = value.charAt(index)
            if (!root._isWordChar(at) && index > 0
                    && root._isWordChar(value.charAt(index - 1))
                    && (at === "" || /\s/.test(at)))
                index -= 1
        }
        var ch = value.charAt(index)
        var word = root._isWordChar(ch)
        var space = !word && /\s/.test(ch)
        var punctuation = !word && !space
        function same(c) {
            if (word)
                return root._isWordChar(c)
            if (space)
                return !root._isWordChar(c) && /\s/.test(c)
            return !root._isWordChar(c) && !/\s/.test(c)
        }
        var start = index
        while (start > 0 && same(value.charAt(start - 1)))
            start -= 1
        var end = index + 1
        while (end < length && same(value.charAt(end)))
            end += 1
        return [start, end]
    }

    function _isLineBreak(ch) {
        return ch === "\n" || ch === "\r"
            || ch === "\u2028" || ch === "\u2029"
    }

    function lineRange(text, pos) {
        var value = String(text || "")
        var length = value.length
        if (length <= 0)
            return [0, 0]
        var p = Math.max(0, Math.min(length, Math.floor(Number(pos) || 0)))
        var start = p
        while (start > 0 && !root._isLineBreak(value.charAt(start - 1)))
            start -= 1
        var end = p
        if (p < length && root._isLineBreak(value.charAt(p)) && p > start) {
            // Cursor resting on the line separator belongs to the line
            // before it (RichText uses U+2028, plain text uses "\n").
        } else {
            while (end < length && !root._isLineBreak(value.charAt(end)))
                end += 1
        }
        if (end < start)
            end = start
        return [start, end]
    }

    function _resetClickState() {
        root._clickCount = 0
        root._lastClickAt = -100000
        root._lastClickIndex = -1
        root._lastClickSegment = ""
        root._lastClickX = 0
        root._lastClickY = 0
    }

    function registerClick(index, segment, x, y, hasAction, now) {
        var stamp = (now === undefined || now === null)
            ? Date.now() : Number(now)
        if (hasAction) {
            root._resetClickState()
            return 0
        }
        var same = root._clickCount > 0
            && index === root._lastClickIndex
            && segment === root._lastClickSegment
            && stamp - root._lastClickAt >= 0
            && stamp - root._lastClickAt <= root.multiClickInterval
            && Math.abs(x - root._lastClickX) <= root.multiClickDistance
            && Math.abs(y - root._lastClickY) <= root.multiClickDistance
        root._clickCount = same ? Math.min(3, root._clickCount + 1) : 1
        root._lastClickAt = stamp
        root._lastClickIndex = index
        root._lastClickSegment = segment || "body"
        root._lastClickX = x
        root._lastClickY = y
        return root._clickCount
    }

    function _segmentHasAction(index, segment, area, x, y) {
        var item = list ? list.itemAtIndex(index) : null
        if (!item)
            return false
        if (segment === "sender" && root.mentionSenders
                && !item.outgoingMessage)
            return true
        if (segment === "quote" && item.replyTarget)
            return true
        if (segment === "body" || segment === "sender"
                || segment === "quote") {
            var editor = item.segmentEditor(segment)
            if (!editor && segment === "body")
                editor = item.bodyTextItem
            if (editor && editor.linkAt) {
                var p = editor.mapFromItem(area, x, y)
                if (editor.linkAt(p.x, p.y))
                    return true
            }
        }
        return false
    }

    function _queueMultiSelection(index, segment, x, y, count) {
        var seg = segment || "body"
        root._multiSelectPending = true
        root._multiSelectKind = count >= 3 ? "line" : "word"
        root._multiSelectIndex = index
        root._multiSelectSegment = seg
        root._multiSelectX = x
        root._multiSelectY = y
        root.selectionPendingIndex = index
        root.selectionPendingSegment = seg
        root.selectionPendingX = x
        root.selectionPendingY = y
        root.selectionAnchorIndex = index
        root.selectionAnchorSegment = seg
        root.selectionAnchorPos = 0
        root.selectionFocusIndex = index
        root.selectionFocusSegment = seg
        root.selectionFocusPos = 0
        root.selectionMoved = false
        if (!root.selectionActive)
            root.selectionActive = true
        var item = list ? list.itemAtIndex(index) : null
        var editor = item ? item.segmentEditor(seg) : null
        if (editor && editor.positionAt)
            root._applyMultiSelection()
    }

    function _applyMultiSelection() {
        if (!root._multiSelectPending)
            return false
        var index = root._multiSelectIndex
        var segment = root._multiSelectSegment
        var item = list ? list.itemAtIndex(index) : null
        var editor = item ? item.segmentEditor(segment) : null
        if (!editor || !editor.positionAt)
            return false
        var text = ""
        try {
            text = String(editor.getText(0, editor.length) || "")
        } catch (e) {
            text = root._segmentText(index, segment)
        }
        var ep = editor.mapFromItem(list.contentItem,
                                    root._multiSelectX, root._multiSelectY)
        var pos = editor.positionAt(ep.x, ep.y)
        if (isNaN(pos))
            pos = 0
        pos = Math.max(0, Math.min(text.length, Math.floor(pos)))
        var range = root._multiSelectKind === "line"
            ? root.lineRange(text, pos) : root.wordRange(text, pos)
        root._multiSelectPending = false
        if (!range || range[1] <= range[0]) {
            root.clearSelection()
            return true
        }
        root.selectSegmentRange(index, segment, range[0],
                                index, segment, range[1])
        chatBridge.primarySelection(root.selectionText())
        return true
    }

    function _activatePendingEditor() {
        if (!root.selectionActive || root.selectionPendingIndex < 0)
            return false
        var item = list ? list.itemAtIndex(root.selectionPendingIndex) : null
        var editor = item ? item.segmentEditor(root.selectionPendingSegment)
            : null
        if (!editor || !editor.positionAt)
            return false
        root.setupSegmentEditor(root.selectionPendingIndex,
                                root.selectionPendingSegment, editor)
        return true
    }

    function prepareSelection(index, segment, x, y) {
        var seg = segment || "body"
        root._multiSelectPending = false
        root._multiSelectIndex = -1
        root._multiSelectSegment = "body"
        root._multiSelectX = 0
        root._multiSelectY = 0
        root.selectionPendingIndex = index
        root.selectionPendingSegment = seg
        root.selectionPendingX = x
        root.selectionPendingY = y
        root.selectionAnchorIndex = index
        root.selectionAnchorSegment = seg
        root.selectionAnchorPos = 0
        root.selectionFocusIndex = index
        root.selectionFocusSegment = seg
        root.selectionFocusPos = 0
        root.selectionMoved = false
        if (!root.selectionActive)
            root.selectionActive = true
        root._activatePendingEditor()
    }

    function beginSelection(index, segment, editor, x, y) {
        root.selectionActive = true
        root.selectionAnchorIndex = index
        root.selectionFocusIndex = index
        root.selectionAnchorSegment = segment || "body"
        root.selectionFocusSegment = segment || "body"
        var ep = editor.mapFromItem(list.contentItem, x, y)
        var pos = editor.positionAt(ep.x, ep.y)
        if (isNaN(pos))
            pos = 0
        pos = Math.max(0, Math.min(editor.length, Math.floor(pos)))
        root.selectionAnchorPos = pos
        root.selectionFocusPos = pos
        root.selectionMoved = false
        root.selectionPendingIndex = -1
        root.selectionPendingSegment = "body"
    }

    function updateSelectionAt(x, y) {
        if (!root.selectionActive)
            return
        root._dragContentX = x
        root._dragContentY = y
        // Drag coordinates are in contentItem space.  Clamp them to the
        // visible viewport before hit-testing so dragging above/below the
        // viewport keeps selecting the edge row while auto-scroll runs.
        var viewTop = Math.max(0, list.contentY)
        var viewBottom = Math.max(viewTop,
            list.contentY + list.height - 1)
        var hitY = Math.max(viewTop, Math.min(viewBottom, y))
        var hitX = Math.max(1, Math.min(Math.max(1, list.width - 1), x))
        var index = list.indexAt(hitX, hitY)
        if (index < 0)
            index = list.indexAt(1, hitY)
        if (index < 0 || index >= list.count)
            return
        var item = list.itemAtIndex(index)
        var segment = "body"
        var pos = 0
        var outside = y < viewTop || y > viewBottom
        if (item) {
            var local = item.mapFromItem(list.contentItem, hitX, hitY)
            segment = item.segmentAt(local.x, local.y)
            var editor = item.segmentEditor(segment)
            if (editor) {
                if (outside) {
                    pos = y < viewTop ? 0 : editor.length
                } else {
                    var ep = editor.mapFromItem(list.contentItem, hitX, hitY)
                    pos = editor.positionAt(ep.x, ep.y)
                    if (isNaN(pos))
                        pos = 0
                    pos = Math.max(0, Math.min(editor.length,
                        Math.floor(pos)))
                }
            } else {
                pos = outside && y < viewTop ? 0
                    : root._segmentLength(index, segment)
            }
        } else {
            pos = outside && y < viewTop ? 0
                : root._segmentLength(index, segment)
        }
        root.selectionFocusIndex = index
        root.selectionFocusSegment = segment
        root.selectionFocusPos = pos
        root.selectionMoved = root.selectionMoved
            || Math.abs(x - root.selectionPressX) > 3
            || Math.abs(y - root.selectionPressY) > 3
        root.applyVisibleSelection()
    }

    function selectRange(firstIndex, firstPos, lastIndex, lastPos) {
        root.selectSegmentRange(firstIndex, "body", firstPos,
                                lastIndex, "body", lastPos)
    }

    function selectSegmentRange(firstIndex, firstSegment, firstPos,
                                lastIndex, lastSegment, lastPos) {
        root._multiSelectPending = false
        root._multiSelectIndex = -1
        root._multiSelectSegment = "body"
        root._multiSelectX = 0
        root._multiSelectY = 0
        root.selectionPendingIndex = -1
        root.selectionPendingSegment = "body"
        root.selectionPendingX = 0
        root.selectionPendingY = 0
        root.selectionActive = true
        root.selectionAnchorIndex = firstIndex
        root.selectionAnchorSegment = firstSegment
        root.selectionAnchorPos = firstPos
        root.selectionFocusIndex = lastIndex
        root.selectionFocusSegment = lastSegment
        root.selectionFocusPos = lastPos
        root.selectionMoved = firstIndex !== lastIndex
            || firstSegment !== lastSegment
            || firstPos !== lastPos
        root.applyVisibleSelection()
    }

    function _finishDragSelection() {
        if (!root.selectionActive)
            return
        root.applyVisibleSelection()
        // Linux PRIMARY selection: selecting text makes it available for
        // middle-click paste without touching the normal clipboard.
        chatBridge.primarySelection(root.selectionText())
    }

    function endSelection(index, segment, editor, x, y, area) {
        root.selectionDragging = false
        var multiClick = root._activeMultiClick
        root._activeMultiClick = 0
        var point = area
            ? area.mapToItem(list.contentItem, x, y)
            : { x: x, y: y }
        var wasDrag = root._dragStarted
        if (wasDrag) {
            root._dragContentX = point.x
            root._dragContentY = point.y
            root.updateSelectionAt(point.x, point.y)
            if (root.selectionPendingIndex >= 0) {
                root._dragReleasePending = true
            } else {
                root._dragStarted = false
                root._finishDragSelection()
            }
            return
        }
        root._dragStarted = false
        if (multiClick >= 2) {
            root._queueMultiSelection(index, segment || "body",
                                      root.selectionPressX,
                                      root.selectionPressY, multiClick)
            return
        }
        var item = list ? list.itemAtIndex(index) : null
        if (!editor && item)
            editor = item.segmentEditor(segment)
        if (!editor && item && segment === "body")
            editor = item.bodyTextItem
        var ep = area && editor
            ? editor.mapFromItem(area, x, y) : { x: x, y: y }
        var link = editor ? (editor.linkAt(ep.x, ep.y) || "") : ""
        if (!link && segment === "sender" && item
                && root.mentionSenders && !item.outgoingMessage) {
            link = "stanza:mention:" + encodeURIComponent(
                item.senderName || "")
        } else if (!link && segment === "quote" && item) {
            link = item.replyTarget
                ? "stanza:jump:" + encodeURIComponent(item.replyTarget)
                : ""
        }
        root.clearSelection()
        if (link)
            chatBridge.openLink(link)
    }

    function normalizeSelectionText(text) {
        // Qt Quick rich-text TextEdit.getText() separates lines with U+2028 /
        // U+2029; normalize for normal clipboard consumers.
        return String(text || "")
            .replace(/\r\n/g, "\n")
            .replace(/\r/g, "\n")
            .replace(/\u2028/g, "\n")
            .replace(/\u2029/g, "\n")
    }

    function selectionText() {
        if (!root.selectionActive)
            return ""
        var bounds = root._selectionBounds()
        var blocks = []
        for (var i = bounds.firstIndex; i <= bounds.lastIndex; i++) {
            var parts = []
            var header = []
            var senderRange = root._rangeForSegment(i, "sender")
            if (senderRange && senderRange[1] > senderRange[0]) {
                header.push(root._segmentText(i, "sender")
                    .substring(senderRange[0], senderRange[1]))
            }
            var timeRange = root._rangeForSegment(i, "time")
            if (timeRange && timeRange[1] > timeRange[0]) {
                header.push(root._segmentText(i, "time")
                    .substring(timeRange[0], timeRange[1]))
            }
            if (header.length)
                parts.push(header.join(" "))
            var quoteRange = root._rangeForSegment(i, "quote")
            if (quoteRange && quoteRange[1] > quoteRange[0]) {
                var quote = root._segmentText(i, "quote")
                    .substring(quoteRange[0], quoteRange[1])
                if (quote)
                    parts.push(quote)
            }
            var bodyRange = root._rangeForSegment(i, "body")
            if (bodyRange && bodyRange[1] > bodyRange[0]) {
                var item = list.itemAtIndex(i)
                var editor = item && item.segmentEditor
                    ? item.segmentEditor("body") : null
                var body = editor
                    ? editor.getText(bodyRange[0], bodyRange[1])
                    : root._segmentText(i, "body")
                        .substring(bodyRange[0], bodyRange[1])
                if (body)
                    parts.push(body)
            }
            if (parts.length)
                blocks.push(parts.join("\n"))
        }
        return root.normalizeSelectionText(blocks.join("\n\n"))
    }

    function setupSegmentEditor(index, segment, editor) {
        if (!editor || !root.selectionActive)
            return
        if (root.selectionPendingIndex === index
                && root.selectionPendingSegment === segment) {
            root.beginSelection(index, segment, editor,
                root.selectionPendingX, root.selectionPendingY)
            if (root._dragReleasePending) {
                root._dragReleasePending = false
                root._dragStarted = false
                root.updateSelectionAt(root._dragContentX,
                                       root._dragContentY)
                root._finishDragSelection()
                return
            }
            if (root._dragStarted)
                root.updateSelectionAt(root._dragContentX,
                                       root._dragContentY)
        } else {
            root.applySelectionToRow(list.itemAtIndex(index), index)
        }
        if (root._multiSelectPending && root._multiSelectIndex === index
                && root._multiSelectSegment === segment)
            root._applyMultiSelection()
    }

    function _recordSegmentPress(index, segment, x, y, hasAction, now) {
        root.forceActiveFocus()
        root.selectionDragging = true
        root._dragStarted = false
        root._dragReleasePending = false
        root._pressIndex = index
        root._pressSegment = segment || "body"
        root._activeMultiClick = root.registerClick(
            index, segment, x, y, hasAction, now)
        root.selectionPressX = x
        root.selectionPressY = y
    }

    function startSegmentPress(index, segment, mouse, area) {
        var point = area.mapToItem(list.contentItem, mouse.x, mouse.y)
        var action = root._segmentHasAction(index, segment, area,
                                            mouse.x, mouse.y)
        root._recordSegmentPress(index, segment, point.x, point.y, action,
                                 Date.now())
    }

    function _beginDragSelection() {
        root._dragStarted = true
        root._dragReleasePending = false
        root._activeMultiClick = 0
        root._resetClickState()
        root.prepareSelection(root._pressIndex, root._pressSegment,
                              root.selectionPressX, root.selectionPressY)
    }

    function cancelSegmentPress() {
        var wasDrag = root._dragStarted
        root.selectionDragging = false
        root._dragStarted = false
        root._dragReleasePending = false
        root._activeMultiClick = 0
        root._resetClickState()
        if (wasDrag)
            root.clearSelection()
    }

    function _dragToContent(x, y) {
        root._dragContentX = x
        root._dragContentY = y
        if (!root._dragStarted)
            root._beginDragSelection()
        root.updateSelectionAt(x, y)
    }

    function dragSegment(mouse, area) {
        var contentPoint = area.mapToItem(list.contentItem, mouse.x, mouse.y)
        var viewPoint = area.mapToItem(list, mouse.x, mouse.y)
        if (!root._dragStarted
                && Math.abs(contentPoint.x - root.selectionPressX) <= 3
                && Math.abs(contentPoint.y - root.selectionPressY) <= 3)
            return
        if (viewPoint.y < -1) {
            list.contentY = Math.max(0, list.contentY - 18)
        } else if (viewPoint.y > list.height + 1) {
            var bottom = root.lastItemBottomPx || list.contentHeight
            list.contentY = Math.min(
                Math.max(0, bottom - list.height),
                list.contentY + 18)
        }
        contentPoint = area.mapToItem(list.contentItem, mouse.x, mouse.y)
        root._dragToContent(contentPoint.x, contentPoint.y)
    }

    function pauseMedia() {
        for (var i = 0; i < list.count; i++) {
            var item = list.itemAtIndex(i)
            if (item && item.pauseMedia)
                item.pauseMedia()
        }
        root.pauseInlineAudio()
    }

    function _notifyInlineAudioState() {
        if (typeof chatBridge === "undefined" || !chatBridge)
            return
        chatBridge.inlineAudioState(
            String(root.inlineAudioOwner || ""),
            !!root.inlineAudioActive,
            !!root.inlineAudioPlaying,
            String(root.inlineAudioUrl || ""))
    }

    function _onInlineAudioFailed(message) {
        if (root.debugImages)
            console.log("QMLIMG[persistent-player] failed:",
                        String(message || ""))
        root.stopInlineAudio()
    }

    function startInlineAudio(url, title, ref) {
        var value = String(url || "")
        if (!value)
            return
        var owner = String(root.chatKey || "")
        var mediaRef = String(ref || "")
        if (root.inlineAudioActive && root.inlineAudioUrl === value
                && String(root.inlineAudioOwner || "") === owner
                && (String(root.inlineAudioRef || "") === ""
                    || mediaRef === ""
                    || root.inlineAudioRef === mediaRef)) {
            if (root.inlineAudioEngine)
                root.inlineAudioEngine.toggle()
            return
        }
        root.inlineAudioUrl = value
        root.inlineAudioTitle = String(title || "")
        root.inlineAudioRef = mediaRef
        root.inlineAudioOwner = owner
        root.inlineAudioActive = true
        root._notifyInlineAudioState()
        if (root.inlineAudioEngine)
            root.inlineAudioEngine.play(value, root.inlineAudioTitle,
                                        root.inlineAudioOwner,
                                        root.inlineAudioRef)
    }

    function toggleInlineAudio() {
        if (root.inlineAudioEngine)
            root.inlineAudioEngine.toggle()
    }

    function pauseInlineAudio() {
        if (root.inlineAudioEngine)
            root.inlineAudioEngine.pause()
    }

    function stopInlineAudio() {
        if (root.inlineAudioEngine)
            root.inlineAudioEngine.stop()
        root.inlineAudioActive = false
        root.inlineAudioUrl = ""
        root.inlineAudioTitle = ""
        root.inlineAudioRef = ""
        root._notifyInlineAudioState()
    }

    function stopInlineAudioFor(ownerKey) {
        var key = String(ownerKey || "")
        if (key && String(root.inlineAudioOwner || "") !== key)
            return
        if (root.inlineAudioActive || root.inlineAudioEngine
                || root.inlineAudioUrl !== "")
            root.stopInlineAudio()
    }

    Loader {
        id: inlineAudioLoader
        objectName: "inlineAudioLoader"
        active: root.inlineAudioActive && root.inlineAudioUrl.length > 0
        source: "InlineAudioEngine.qml"
        visible: false
        onLoaded: {
            root.inlineAudioEngine = item
            item.debugImages = root.debugImages
            item.failed.connect(root._onInlineAudioFailed)
            item.playingChanged.connect(root._notifyInlineAudioState)
            if (root.inlineAudioActive && root.inlineAudioUrl.length > 0)
                item.play(root.inlineAudioUrl, root.inlineAudioTitle,
                          root.inlineAudioOwner, root.inlineAudioRef)
            root._notifyInlineAudioState()
        }
        onActiveChanged: {
            if (!active)
                root.inlineAudioEngine = null
        }
    }

    function setScrollSuspended(value) {
        root.scrollSuspended = !!value
        if (root.scrollSuspended)
            root._bottomHit = false
    }

    function setAnchorRestorePending(value) {
        root.anchorRestorePending = !!value
        if (root.anchorRestorePending) {
            root._stickBottom = false
            root._bottomUserRequested = false
            root.bottomLocked = true
            root._bottomHit = false
        }
    }

    function releaseBottomLock() {
        root.bottomLocked = false
        if (!root._bottomUserRequested || !root.atRealBottom())
            root._bottomHit = false
    }

    onAnchorRestorePendingChanged: {
        if (root.anchorRestorePending) {
            root._stickBottom = false
            root._bottomUserRequested = false
            root.bottomLocked = true
            root._bottomHit = false
        }
    }

    onBottomLockedChanged: {
        if (root.bottomLocked)
            root._bottomHit = false
    }

    Shortcut {
        sequences: [StandardKey.Copy]
        context: Qt.WindowShortcut
        enabled: root.selectionActive
        onActivated: chatBridge.copyText(root.selectionText())
    }

    Timer {
        id: visibleTimer
        interval: 80
        repeat: false
        onTriggered: root.sendVisibleRefsNow()
    }

    Timer {
        id: pinTimer
        interval: 90
        repeat: false
        onTriggered: root._flushPendingPin()
    }

    Timer {
        id: visiblePoll
        interval: 250
        repeat: true
        running: root.visible && root.viewActive
        onTriggered: root.sendVisibleRefsNow()
    }

    Timer {
        id: extentTimer
        interval: 180
        repeat: false
        onTriggered: {
            if (root._modelReplacing)
                return
            if (Date.now() - root._lastUserScrollAt < 350) {
                extentTimer.restart()
                return
            }
            root._acceptScrollExtent(false)
        }
    }

    ListView {
        id: list
        anchors.fill: parent
        anchors.margins: 2
        anchors.rightMargin: 14
        clip: true
        cacheBuffer: list.count <= root.materializeLimit
            ? root.materializeBuffer
            : Math.max(1200, Math.min(
                2000, Math.round(list.height * 1.5)))
        reuseItems: false
        interactive: false
        model: chatModel
        spacing: 1
        boundsBehavior: Flickable.StopAtBounds

        footer: Item {
            width: list.width
            height: root._bottomPad + root.typingHeight
            Text {
                objectName: "typingIndicator"
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.topMargin: 4
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                text: root.typingText
                visible: !!root.typingText
                color: root.mutedColor
                font.family: root.bodyFontFamily
                font.pixelSize: Math.max(9, root.senderFontSize)
                elide: Text.ElideRight
            }
        }

        WheelHandler {
            acceptedDevices: PointerDevice.Mouse
            onWheel: function(event) {
                if (!event.angleDelta.y)
                    return
                if (event.modifiers & Qt.ControlModifier) {
                    chatBridge.zoomStep(event.angleDelta.y > 0 ? 1 : -1)
                    event.accepted = true
                    return
                }
                var delta = event.angleDelta.y * root.wheelScrollFactor
                root._updateScrollMetrics()
                var contentMaxY = root._maxScrollY()
                var oldY = list.contentY
                // One range for both directions, matching the custom
                // scrollbar thumb.  _maxScrollY() also trims a stale footer
                // pad/inflated estimate down to the real last delegate.
                var target = Math.max(0, Math.min(
                    contentMaxY, oldY - delta))
                root._lastUserScrollAt = Date.now()
                if (delta > 0) {
                    root._stickBottom = false
                    root._followPending = false
                }
                root._scrollToY(target)
                if (delta > 0 && list.contentY <= 1) {
                    if (root.debugBottom)
                        chatBridge.wheelLog("near-at-top contentY="
                            + list.contentY + " contentH="
                            + list.contentHeight)
                    root._triggerNearTop("wheel")
                }
                if (root.debugBottom && delta > 0
                        && Math.abs(target - oldY) < 0.5)
                    chatBridge.wheelLog("stuck-up contentY=" + oldY
                        + " target=" + target + " limit=" + contentMaxY
                        + " contentH=" + list.contentHeight
                        + " lastBottom=" + root.lastItemBottomPx
                        + " lastVisible=" + root.lastVisibleIndex)
                if (root.debugBottom && delta < 0
                        && Math.abs(target - oldY) < 0.5)
                    chatBridge.wheelLog("stuck-down contentY=" + oldY
                        + " target=" + target + " limit=" + contentMaxY
                        + " contentH=" + list.contentHeight
                        + " lastBottom=" + root.lastItemBottomPx
                        + " lastVisible=" + root.lastVisibleIndex)
                if (delta < 0
                        && (target >= contentMaxY - 1
                            || root.atRealBottom())) {
                    root._bottomUserRequested = true
                    if (!root._bottomHit && !root._pinning) {
                        if (!root.lastItemReady || !root.atRealBottom()
                                || root.lastItemBottomPx < list.contentY - 0.5
                                || root.lastItemBottomPx
                                    > list.contentY + list.height + 2
                                || (root.lastVisibleIndex >= 0
                                    && root.lastVisibleIndex < list.count - 1))
                            root._scrollToLastItem("wheel")
                        Qt.callLater(root.reportBottomIfAtEnd)
                    }
                }
                event.accepted = true
            }
        }

        delegate: Item {
            id: row
            width: list.width
            height: content.implicitHeight + 8
            property var quickData: model.quickResponse
            property bool quickActive: model.quickResponseActive
            property string quickRef: model.quickResponseRef || ""
            property string stableRef: model.replyAbleId || model.ref || ""
            property string markerKey: String(model.replyAbleId
                || model.ref || model.messageId || "")
            property bool markerActive: !!model.unreadMarker
                && model.kind !== "status"
            property var reactionsData: model.reactions || []
            property var bodyEditor: bodyEditLoader.item
            property alias bodyMouse: bodySelect
            property alias bodyTextItem: bodyText
            property string senderName: model.sender || ""
            property bool outgoingMessage: !!model.outgoing
            property string replyTarget: model.replyQuote
                && model.replyQuote.target ? model.replyQuote.target : ""

            function pauseMedia() {
                if (inlineMedia.item && inlineMedia.item.pause)
                    inlineMedia.item.pause()
            }

            function segmentEditor(segment) {
                if (segment === "sender")
                    return senderEditLoader.item
                if (segment === "time")
                    return timeEditLoader.item
                if (segment === "quote")
                    return quoteLoader.item
                        ? quoteLoader.item.quoteEditLoader.item : null
                return bodyEditLoader.item
            }

            function segmentAt(localX, localY) {
                var p = senderText.mapFromItem(row, localX, localY)
                if (p.x >= 0 && p.y >= 0 && p.x <= senderText.width
                        && p.y <= senderText.height)
                    return "sender"
                p = timeText.mapFromItem(row, localX, localY)
                if (p.x >= 0 && p.y >= 0 && p.x <= timeText.width
                        && p.y <= timeText.height)
                    return "time"
                var quoteItem = quoteLoader.item
                if (quoteItem && quoteItem.quoteText.height > 0) {
                    var quoteText = quoteItem.quoteText
                    p = quoteText.mapFromItem(row, localX, localY)
                    if (p.x >= 0 && p.y >= 0 && p.x <= quoteText.width
                            && p.y <= quoteText.height)
                        return "quote"
                }
                return "body"
            }

            function showContext(mouse, segment, area) {
                var p = area.mapToItem(row, mouse.x, mouse.y)
                var gp = row.mapToGlobal(p.x, p.y)
                var editor = segmentEditor(segment) || bodyText
                var local = editor.mapFromItem(area, mouse.x, mouse.y)
                var link = editor && editor.linkAt
                    ? (editor.linkAt(local.x, local.y) || "") : ""
                chatBridge.messageContext(
                    model.replyAbleId || model.ref || "",
                    model.sender || "", model.time || "",
                    root.selectionText() || model.body || "",
                    model.media && model.media.url
                        ? model.media.url : "",
                    link, gp.x, gp.y)
            }

            Component {
                id: segmentEditComponent
                TextEdit {
                    readOnly: true
                    selectByMouse: false
                    persistentSelection: true
                    activeFocusOnPress: false
                    cursorVisible: false
                    selectionColor: root.textSelectionColor
                    selectedTextColor: root.textColor
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.NoWrap
                    clip: true
                }
            }

            function _markerLabelHeight() {
                return unreadDividerLabel
                    ? unreadDividerLabel.implicitHeight + 2 : 0
            }

            function _syncRowMarker() {
                root._syncUnreadMarker(markerKey, markerActive, y,
                    _markerLabelHeight())
            }

            onMarkerActiveChanged: {
                if (markerActive)
                    _syncRowMarker()
                else
                    root._syncUnreadMarker(markerKey, false, 0, 0)
            }
            onYChanged: if (markerActive) _syncRowMarker()
            onMarkerKeyChanged: if (markerActive) _syncRowMarker()

            Component.onCompleted: {
                root.applySelectionToRow(row, index)
                if (markerActive)
                    _syncRowMarker()
            }
            Component.onDestruction: {
                if (markerActive)
                    root._syncUnreadMarker(markerKey, false, 0, 0)
            }

            Rectangle {
                anchors.fill: parent
                color: root.highlightRef && model.ref === root.highlightRef
                    ? "#fff3cd" : "transparent"
                opacity: root.highlightRef && model.ref === root.highlightRef
                    ? 0.55 : 0
            }

            Item {
                id: unreadDivider
                objectName: "unreadDivider"
                anchors.top: parent.top
                width: parent.width
                height: unreadDivider.marked ? 2 : 1
                visible: model.kind !== "status"
                readonly property bool marked: !!model.unreadMarker
                readonly property real labelTop: {
                    var normal = 1 - Math.ceil(
                        unreadDividerLabel.implicitHeight / 2)
                    if (!list)
                        return normal
                    var lineTop = row.y - list.contentY
                    return lineTop >= 0 ? Math.max(normal, -lineTop) : normal
                }

                Rectangle {
                    id: unreadDividerLine
                    objectName: "unreadDividerLine"
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    height: unreadDivider.marked ? 2 : 1
                    color: unreadDivider.marked ? root.unreadColor
                        : root.separatorColor
                    opacity: unreadDivider.marked ? 1.0 : 0.5
                }
                Rectangle {
                    id: unreadDividerMask
                    objectName: "unreadDividerMask"
                    visible: unreadDivider.marked
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: unreadDivider.labelTop - 1
                    width: unreadDividerLabel.implicitWidth + 12
                    height: unreadDividerLabel.implicitHeight + 2
                    color: root.backgroundColor
                    z: 1
                }
                Text {
                    id: unreadDividerLabel
                    objectName: "unreadDividerLabel"
                    visible: unreadDivider.marked
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: unreadDivider.labelTop
                    text: root.unreadLabel
                    color: root.unreadColor
                    font.family: root.bodyFontFamily
                    font.pixelSize: Math.max(8,
                        Math.round(root.bodyFontSize * 0.85))
                    font.bold: true
                    z: 2
                }
            }

            HoverHandler {
                id: rowHover
                acceptedDevices: PointerDevice.Mouse
            }

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.RightButton
                onClicked: function(mouse) {
                    var p = mapToGlobal(mouse.x, mouse.y)
                    var editor = row.bodyEditor || bodyText
                    var local = editor.mapFromItem(row, mouse.x, mouse.y)
                    var link = editor.linkAt(local.x, local.y) || ""
                    chatBridge.messageContext(
                        model.replyAbleId || model.ref || "",
                        model.sender || "", model.time || "",
                        root.selectionText() || model.body || "",
                        model.media && model.media.url
                            ? model.media.url : "",
                        link, p.x, p.y)
                }
            }

            Column {
                id: content
                x: 6
                y: 4
                width: Math.max(20, parent.width - 12)
                spacing: 2

                Loader {
                    width: parent.width
                    active: model.kind === "status"
                    sourceComponent: statusTextComponent
                }

                Component {
                    id: statusTextComponent
                    Item {
                        id: statusRow
                        objectName: "statusRow"
                        width: parent ? parent.width : 0
                        property int timeGap: 6
                        readonly property bool hasTime: model.kind === "status"
                            && String(model.time || "").length > 0
                        implicitWidth: width
                        implicitHeight: Math.max(1,
                            statusText.implicitHeight,
                            statusTime.visible
                                ? statusTime.implicitHeight : 0)
                        height: implicitHeight

                        Text {
                            id: statusText
                            objectName: "statusText"
                            width: Math.max(0, parent.width
                                - (statusTime.visible
                                    ? statusTime.implicitWidth
                                      + statusRow.timeGap : 0))
                            text: model.kind === "status"
                                ? (model.bodyHtml || "") : ""
                            color: root.mutedColor
                            font.family: root.bodyFontFamily
                            font.pixelSize: Math.max(9, root.senderFontSize)
                            font.italic: true
                            wrapMode: Text.Wrap
                            textFormat: Text.RichText
                            onLinkActivated: function(link) {
                                chatBridge.openLink(link)
                            }
                        }
                        Text {
                            id: statusTime
                            objectName: "statusTime"
                            visible: statusRow.hasTime
                            anchors.top: parent.top
                            anchors.right: parent.right
                            text: statusRow.hasTime
                                ? String(model.time || "") : ""
                            color: root.mutedColor
                            font.family: root.timeFontFamily
                            font.pixelSize: Math.max(8, root.timeFontSize)
                        }
                    }
                }

                Row {
                    id: messageRow
                    visible: model.kind !== "status"
                    width: parent.width
                    spacing: avatar.visible ? 6 : 0

                    Image {
                        id: avatar
                        // Two text lines (nick + message body), scaled with the
                        // chat fonts; PreserveAspectFit keeps the portrait
                        // aspect instead of stretching it.
                        property real avatarSize: Math.max(40,
                            Math.ceil(root.senderFontSize * 1.4
                                + root.bodyFontSize * 1.4 + 2))
                        width: visible ? avatarSize : 0
                        height: visible ? avatarSize : 0
                        visible: !!model.avatar
                        source: model.avatar || ""
                        asynchronous: true
                        fillMode: Image.PreserveAspectFit
                        onStatusChanged: if (status === Image.Error)
                            root._logImageError("avatar", source)
                    }

                    Column {
                        width: Math.max(20, parent.width
                            - (avatar.visible
                                ? avatar.width + messageRow.spacing : 0))
                        spacing: 1

                        Row {
                            id: headerRow
                            width: parent.width
                            spacing: 5
                            Item {
                                id: senderBox
                                width: Math.max(20, headerRow.width
                                    - timeBox.width - 6
                                    - root.actionSlotWidth - 8)
                                height: Math.max(1, senderText.height)
                                Text {
                                    id: senderText
                                    text: model.sender || ""
                                    color: model.outgoing
                                        ? root.outgoingColor
                                        : (model.senderColor
                                            || root.incomingColor)
                                    font.family: root.senderFontFamily
                                    font.pixelSize: Math.max(9,
                                        root.senderFontSize)
                                    font.bold: true
                                    elide: Text.ElideRight
                                    width: parent.width
                                    visible: !senderEditLoader.visible
                                }
                                Loader {
                                    id: senderEditLoader
                                    anchors.fill: parent
                                    active: root._selectionSegmentActive(
                                        index, "sender")
                                    sourceComponent: segmentEditComponent
                                    visible: status === Loader.Ready
                                    onLoaded: {
                                        item.width = senderBox.width
                                        item.height = senderBox.height
                                        item.text = model.sender || ""
                                        item.color = model.outgoing
                                            ? root.outgoingColor
                                            : (model.senderColor
                                                || root.incomingColor)
                                        item.font.family = root.senderFontFamily
                                        item.font.pixelSize = Math.max(9,
                                            root.senderFontSize)
                                        item.font.bold = true
                                        root.setupSegmentEditor(index,
                                            "sender", item)
                                    }
                                }
                                MouseArea {
                                    id: senderSelect
                                    anchors.left: parent.left
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: Math.max(1, Math.min(parent.width,
                                        senderText.contentWidth))
                                    height: parent.height
                                    acceptedButtons: Qt.LeftButton
                                        | Qt.RightButton
                                    hoverEnabled: true
                                    preventStealing: true
                                    cursorShape: root.mentionSenders
                                        && !model.outgoing
                                        ? Qt.PointingHandCursor : Qt.IBeamCursor
                                    onPressed: function(mouse) {
                                        if (mouse.button === Qt.RightButton) {
                                            row.showContext(mouse, "sender",
                                                senderSelect)
                                            return
                                        }
                                        root.startSegmentPress(index,
                                            "sender", mouse, senderSelect)
                                    }
                                    onPositionChanged: function(mouse) {
                                        if (!pressed || !(mouse.buttons
                                                & Qt.LeftButton))
                                            return
                                        root.dragSegment(mouse, senderSelect)
                                    }
                                    onReleased: function(mouse) {
                                        root.selectionDragging = false
                                        if (mouse.button === Qt.LeftButton)
                                            root.endSelection(index, "sender",
                                                senderEditLoader.item,
                                                mouse.x, mouse.y, senderSelect)
                                    }
                                    onCanceled: root.cancelSegmentPress()
                                }
                            }
                            Item {
                                id: messageActionsSlot
                                objectName: "messageActionsSlot"
                                width: root.actionSlotWidth
                                height: root.actionBarHeight
                                Loader {
                                    id: messageActions
                                    objectName: "messageActionsLoader"
                                    anchors.fill: parent
                                    active: rowHover.hovered
                                        && model.kind !== "status"
                                    sourceComponent: actionsComponent
                                }
                                Component {
                                    id: actionsComponent
                                    Item {
                                        id: actionsRoot
                                        objectName: "messageActionsRoot"
                                        width: root.actionSlotWidth
                                        height: root.actionBarHeight

                                        Rectangle {
                                            id: actionBackground
                                            objectName: "messageActionBackground"
                                            anchors.centerIn: parent
                                            width: actionsRow.implicitWidth + 4
                                            height: root.actionBarHeight
                                            radius: 4
                                            color: root.actionBgColor
                                        }

                                        Row {
                                            id: actionsRow
                                            objectName: "messageActionsRow"
                                            z: 1
                                            anchors.centerIn: parent
                                            spacing: 1

                                            Item {
                                                id: reactAction
                                                width: root.actionWidth
                                                height: root.actionHeight
                                                Rectangle {
                                                    anchors.fill: parent
                                                    radius: 3
                                                    color: reactMouse.containsMouse
                                                        ? root.actionHoverColor
                                                        : "transparent"
                                                }
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "🙂"
                                                    font.family: root.emojiFontFamily
                                                    font.pixelSize: root.actionFontSize
                                                    color: root.actionFgColor
                                                }
                                                MouseArea {
                                                    id: reactMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: chatBridge.openLink(
                                                        "stanza:react:"
                                                        + encodeURIComponent(
                                                            model.replyAbleId
                                                            || model.ref))
                                                }
                                                ToolTip {
                                                    visible: reactMouse.containsMouse
                                                    text: root.actionReactLabel
                                                }
                                            }

                                            Item {
                                                id: replyAction
                                                width: root.actionWidth
                                                height: root.actionHeight
                                                Rectangle {
                                                    anchors.fill: parent
                                                    radius: 3
                                                    color: replyMouse.containsMouse
                                                        ? root.actionHoverColor
                                                        : "transparent"
                                                }
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "↰"
                                                    font.family: root.bodyFontFamily
                                                    font.pixelSize: root.actionFontSize
                                                    color: root.actionFgColor
                                                }
                                                MouseArea {
                                                    id: replyMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: chatBridge.openLink(
                                                        "stanza:reply:"
                                                        + encodeURIComponent(
                                                            model.replyAbleId
                                                            || model.ref) + "//"
                                                        + encodeURIComponent(
                                                            model.sender || "") + "/"
                                                        + encodeURIComponent(
                                                            model.body || ""))
                                                }
                                                ToolTip {
                                                    visible: replyMouse.containsMouse
                                                    text: root.actionReplyLabel
                                                }
                                            }

                                            Item {
                                                id: editAction
                                                visible: model.outgoing
                                                width: root.actionWidth
                                                height: root.actionHeight
                                                Rectangle {
                                                    anchors.fill: parent
                                                    radius: 3
                                                    color: editMouse.containsMouse
                                                        ? root.actionHoverColor
                                                        : "transparent"
                                                }
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "✎"
                                                    font.family: root.bodyFontFamily
                                                    font.pixelSize: root.actionFontSize
                                                    color: root.actionFgColor
                                                }
                                                MouseArea {
                                                    id: editMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: chatBridge.openLink(
                                                        "stanza:edit:"
                                                        + encodeURIComponent(
                                                            model.replyAbleId
                                                            || model.ref))
                                                }
                                                ToolTip {
                                                    visible: editMouse.containsMouse
                                                    text: root.actionEditLabel
                                                }
                                            }

                                            Item {
                                                id: deleteAction
                                                visible: model.outgoing
                                                    || model.moderatable
                                                width: root.actionWidth
                                                height: root.actionHeight
                                                Rectangle {
                                                    anchors.fill: parent
                                                    radius: 3
                                                    color: deleteMouse.containsMouse
                                                        ? root.actionHoverColor
                                                        : "transparent"
                                                }
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "✕"
                                                    font.family: root.bodyFontFamily
                                                    font.pixelSize: root.actionFontSize
                                                    color: root.actionFgColor
                                                }
                                                MouseArea {
                                                    id: deleteMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: chatBridge.openLink(
                                                        model.outgoing
                                                            ? "stanza:delete:"
                                                                + encodeURIComponent(
                                                                    model.replyAbleId
                                                                    || model.ref)
                                                            : "stanza:moderate:"
                                                                + encodeURIComponent(
                                                                    model.replyAbleId
                                                                    || model.ref))
                                                }
                                                ToolTip {
                                                    visible: deleteMouse.containsMouse
                                                    text: model.outgoing
                                                        ? root.actionDeleteLabel
                                                        : root.actionModerateLabel
                                                }
                                            }

                                            Item {
                                                id: menuAction
                                                width: root.actionWidth
                                                height: root.actionHeight
                                                Rectangle {
                                                    anchors.fill: parent
                                                    radius: 3
                                                    color: menuMouse.containsMouse
                                                        ? root.actionHoverColor
                                                        : "transparent"
                                                }
                                                Text {
                                                    anchors.centerIn: parent
                                                    text: "..."
                                                    font.family: root.bodyFontFamily
                                                    font.pixelSize: root.actionFontSize
                                                    color: root.actionFgColor
                                                }
                                                MouseArea {
                                                    id: menuMouse
                                                    anchors.fill: parent
                                                    hoverEnabled: true
                                                    cursorShape: Qt.PointingHandCursor
                                                    onClicked: function(mouse) {
                                                        var p = mapToGlobal(
                                                            mouse.x, mouse.y)
                                                        chatBridge.messageContext(
                                                            model.replyAbleId
                                                                || model.ref || "",
                                                            model.sender || "",
                                                            model.time || "",
                                                            root.selectionText()
                                                                || model.body || "",
                                                            model.media
                                                                && model.media.url
                                                                ? model.media.url : "",
                                                            "", p.x, p.y)
                                                    }
                                                }
                                                ToolTip {
                                                    visible: menuMouse.containsMouse
                                                    text: root.actionMenuLabel
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            Item {
                                id: timeBox
                                objectName: "messageTimeBox"
                                property string readTitle: String(model.readTitle || "")
                                property bool hasReceipts: !!model.outgoing
                                    && (!!model.delivered || readTitle.length > 0)
                                width: root.timeReserveWidth
                                height: Math.max(1, timeTextArea.height)

                                Item {
                                    id: timeTextArea
                                    anchors.right: parent.right
                                    anchors.top: parent.top
                                    width: Math.max(1, timeText.implicitWidth)
                                    height: Math.max(1, timeText.height)

                                    Text {
                                        id: timeText
                                        objectName: "messageTime"
                                        text: model.time || ""
                                        color: root.mutedColor
                                        font.family: root.timeFontFamily
                                        font.pixelSize: Math.max(8,
                                            root.timeFontSize)
                                        width: parent.width
                                        visible: !timeEditLoader.visible
                                    }
                                    Loader {
                                        id: timeEditLoader
                                        anchors.fill: parent
                                        active: root._selectionSegmentActive(
                                            index, "time")
                                        sourceComponent: segmentEditComponent
                                        visible: status === Loader.Ready
                                        onLoaded: {
                                            item.width = timeTextArea.width
                                            item.height = timeTextArea.height
                                            item.text = model.time || ""
                                            item.color = root.mutedColor
                                            item.font.family = root.timeFontFamily
                                            item.font.pixelSize = Math.max(8,
                                                root.timeFontSize)
                                            root.setupSegmentEditor(index,
                                                "time", item)
                                        }
                                    }
                                    MouseArea {
                                        id: timeSelect
                                        objectName: "timeSelect"
                                        anchors.fill: parent
                                        acceptedButtons: Qt.LeftButton
                                            | Qt.RightButton
                                        hoverEnabled: true
                                        preventStealing: true
                                        cursorShape: Qt.IBeamCursor
                                        onPressed: function(mouse) {
                                            if (mouse.button
                                                    === Qt.RightButton) {
                                                row.showContext(mouse, "time",
                                                    timeSelect)
                                                return
                                            }
                                            root.startSegmentPress(index,
                                                "time", mouse, timeSelect)
                                        }
                                        onPositionChanged: function(mouse) {
                                            if (!pressed || !(mouse.buttons
                                                    & Qt.LeftButton))
                                                return
                                            root.dragSegment(mouse, timeSelect)
                                        }
                                        onReleased: function(mouse) {
                                            root.selectionDragging = false
                                            if (mouse.button
                                                    === Qt.LeftButton)
                                                root.endSelection(index, "time",
                                                    timeEditLoader.item,
                                                    mouse.x, mouse.y,
                                                    timeSelect)
                                        }
                                        onCanceled: root.cancelSegmentPress()
                                    }
                                }

                            }
                        }

                        Loader {
                            id: quoteLoader
                            width: parent.width
                            active: !!(model.replyQuote
                                && (model.replyQuote.snippet
                                    || model.replyQuote.sender))
                            sourceComponent: quoteComponent
                        }
                        Component {
                            id: quoteComponent
                            Item {
                                width: quoteLoader.width
                                height: quoteText.height + 6
                                property alias quoteText: quoteText
                                property alias quoteEditLoader: quoteEditLoader
                            Rectangle {
                                anchors.fill: parent
                                radius: 3
                                color: root.mutedColor
                                opacity: 0.10
                            }
                            Rectangle {
                                width: 3
                                height: parent.height
                                radius: 1
                                color: root.mutedColor
                                opacity: 0.45
                            }
                            Text {
                                id: quoteText
                                x: 8
                                y: 3
                                width: parent.width - 12
                                text: model.replyQuote
                                    ? ("↰ " + (model.replyQuote.sender || "") +
                                       (model.replyQuote.snippet
                                        ? ": " + model.replyQuote.snippet : ""))
                                    : ""
                                color: root.mutedColor
                                font.family: root.timeFontFamily
                                font.pixelSize: Math.max(8, root.timeFontSize)
                                wrapMode: Text.Wrap
                                elide: Text.ElideRight
                                maximumLineCount: 2
                                visible: !quoteEditLoader.visible
                            }
                            Loader {
                                id: quoteEditLoader
                                anchors.fill: quoteText
                                active: root._selectionSegmentActive(
                                    index, "quote")
                                sourceComponent: segmentEditComponent
                                visible: status === Loader.Ready
                                onLoaded: {
                                    item.width = quoteText.width
                                    item.height = quoteText.height
                                    item.text = quoteText.text
                                    item.color = root.mutedColor
                                    item.font.family = root.timeFontFamily
                                    item.font.pixelSize = Math.max(8,
                                        root.timeFontSize)
                                    item.wrapMode = TextEdit.Wrap
                                    root.setupSegmentEditor(index, "quote",
                                        item)
                                }
                            }
                            MouseArea {
                                id: quoteSelect
                                anchors.fill: quoteText
                                acceptedButtons: Qt.LeftButton
                                    | Qt.RightButton
                                hoverEnabled: true
                                preventStealing: true
                                cursorShape: row.replyTarget
                                    ? Qt.PointingHandCursor : Qt.IBeamCursor
                                onPressed: function(mouse) {
                                    if (mouse.button === Qt.RightButton) {
                                        row.showContext(mouse, "quote",
                                            quoteSelect)
                                        return
                                    }
                                    root.startSegmentPress(index, "quote",
                                        mouse, quoteSelect)
                                }
                                onPositionChanged: function(mouse) {
                                    if (!pressed || !(mouse.buttons
                                            & Qt.LeftButton))
                                        return
                                    root.dragSegment(mouse, quoteSelect)
                                }
                                onReleased: function(mouse) {
                                    root.selectionDragging = false
                                    if (mouse.button === Qt.LeftButton)
                                        root.endSelection(index, "quote",
                                            quoteEditLoader.item,
                                            mouse.x, mouse.y, quoteSelect)
                                }
                                onCanceled: root.cancelSegmentPress()
                            }
                            }
                        }

                        Item {
                            id: bodyArea
                            objectName: "messageBodyArea"
                            width: parent.width
                            height: bodyBox.height
                            z: 1

                            Item {
                                id: bodyBox
                                objectName: "messageBodyBox"
                                readonly property bool hasBody: (model.displayHtml
                                    || model.bodyHtml || "").length > 0
                                visible: hasBody
                                width: parent.width
                                height: hasBody
                                    ? Math.max(1, bodyText.implicitHeight) : 0

                                Text {
                                    id: bodyText
                                    objectName: "bodyText"
                                    width: Math.max(0, parent.width
                                        - (model.outgoing
                                            ? root.receiptGutterWidth : 0))
                                    visible: !bodyEditLoader.visible
                                    text: model.displayHtml || model.bodyHtml || ""
                                    color: root.textColor
                                    font.family: root.bodyFontFamily
                                    font.pixelSize: root.bodyFontSize
                                    font.italic: model.kind === "action"
                                    wrapMode: Text.Wrap
                                    textFormat: Text.RichText
                                    onLinkActivated: function(link) {
                                        chatBridge.openLink(link)
                                    }
                                }

                                Component {
                                    id: bodyEditComponent
                                    TextEdit {
                                        id: bodyEdit
                                        objectName: "bodyEdit"
                                        readOnly: true
                                        selectByMouse: false
                                        persistentSelection: true
                                        activeFocusOnPress: false
                                        cursorVisible: false
                                        selectionColor: root.textSelectionColor
                                        selectedTextColor: root.textColor
                                        wrapMode: TextEdit.Wrap
                                        textFormat: TextEdit.RichText
                                        onLinkActivated: function(link) {
                                            chatBridge.openLink(link)
                                        }
                                    }
                                }

                                Loader {
                                    id: bodyEditLoader
                                    width: bodyText.width
                                    height: bodyBox.height
                                    active: root._selectionSegmentActive(index,
                                        "body")
                                    sourceComponent: bodyEditComponent
                                    visible: status === Loader.Ready
                                    onLoaded: {
                                        item.width = bodyText.width
                                        item.height = bodyBox.height
                                        item.text = model.displayHtml
                                            || model.bodyHtml || ""
                                        item.color = root.textColor
                                        item.font.family = root.bodyFontFamily
                                        item.font.pixelSize = root.bodyFontSize
                                        item.font.italic = model.kind === "action"
                                        root.setupSegmentEditor(index, "body", item)
                                    }
                                }

                                MouseArea {
                                    id: bodySelect
                                    objectName: "bodySelect"
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    width: bodyText.width
                                    height: parent.height
                                    acceptedButtons: Qt.LeftButton
                                        | Qt.RightButton
                                    hoverEnabled: true
                                    preventStealing: true
                                    property bool overLink: false
                                    function updateLinkCursor(x, y) {
                                        var editor = bodyEditLoader.visible
                                            ? bodyEditLoader.item : bodyText
                                        if (!editor || !editor.linkAt) {
                                            overLink = false
                                            return
                                        }
                                        var p = editor.mapFromItem(bodySelect, x, y)
                                        overLink = !!(editor.linkAt(p.x, p.y) || "")
                                    }
                                    cursorShape: overLink
                                        ? Qt.PointingHandCursor : Qt.IBeamCursor
                                    onEntered: updateLinkCursor(mouseX, mouseY)
                                    onExited: overLink = false
                                    onPressed: function(mouse) {
                                        mouse.accepted = true
                                        if (mouse.button === Qt.RightButton) {
                                            row.showContext(mouse, "body",
                                                bodySelect)
                                            return
                                        }
                                        root.startSegmentPress(index, "body",
                                            mouse, bodySelect)
                                    }
                                    onPositionChanged: function(mouse) {
                                        updateLinkCursor(mouse.x, mouse.y)
                                        if (!pressed || !(mouse.buttons
                                                & Qt.LeftButton))
                                            return
                                        root.dragSegment(mouse, bodySelect)
                                    }
                                    onReleased: function(mouse) {
                                        root.selectionDragging = false
                                        if (mouse.button === Qt.LeftButton)
                                            root.endSelection(index, "body",
                                                bodyEditLoader.item,
                                                mouse.x, mouse.y, bodySelect)
                                    }
                                    onCanceled: root.cancelSegmentPress()
                                }
                            }

                            Row {
                                id: receiptRow
                                objectName: "receiptRow"
                                visible: timeBox.hasReceipts
                                anchors.right: parent.right
                                // Text places the marks beside its first line;
                                // a media-only message (e.g. a screenshot with
                                // no caption) places them beside the preview's
                                // first line in the reserved right gutter.
                                y: bodyBox.hasBody ? 0
                                    : (inlineMedia.active
                                        ? Math.max(0,
                                            inlineMedia.y - bodyArea.y)
                                        : (mediaImageLoader.active
                                            ? Math.max(0,
                                                mediaImageLoader.y
                                                    - bodyArea.y)
                                            : 0))
                                spacing: 4
                                height: visible ? implicitHeight : 0
                                z: 2

                                Item {
                                    id: readReceipt
                                    objectName: "readReceipt"
                                    visible: timeBox.hasReceipts
                                        && timeBox.readTitle.length > 0
                                    width: visible
                                        ? readReceiptGlyph.implicitWidth : 0
                                    height: visible
                                        ? root.receiptGlyphHeight : 0
                                    Text {
                                        id: readReceiptGlyph
                                        objectName: "readReceiptGlyph"
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "\uD83D\uDC41"
                                        color: root.mutedColor
                                        font.family: root.emojiFontFamily
                                            || root.bodyFontFamily
                                        font.pixelSize: Math.max(8,
                                            root.timeFontSize)
                                    }
                                    MouseArea {
                                        id: readReceiptMouse
                                        anchors.fill: parent
                                        acceptedButtons: Qt.NoButton
                                        hoverEnabled: true
                                        cursorShape: Qt.WhatsThisCursor
                                    }
                                    ToolTip {
                                        objectName: "readReceiptToolTip"
                                        visible: readReceiptMouse.containsMouse
                                            && readReceipt.visible
                                        text: timeBox.readTitle
                                        delay: 250
                                    }
                                }
                                Item {
                                    id: deliveryReceipt
                                    objectName: "deliveryReceipt"
                                    visible: timeBox.hasReceipts
                                        && !!model.delivered
                                    width: visible
                                        ? deliveryReceiptGlyph.implicitWidth : 0
                                    height: visible
                                        ? root.receiptGlyphHeight : 0
                                    Text {
                                        id: deliveryReceiptGlyph
                                        objectName: "deliveryReceiptGlyph"
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "\u2713"
                                        color: root.mutedColor
                                        font.family: root.timeFontFamily
                                        font.pixelSize: Math.max(8,
                                            root.timeFontSize)
                                    }
                                    MouseArea {
                                        id: deliveryReceiptMouse
                                        anchors.fill: parent
                                        acceptedButtons: Qt.NoButton
                                        hoverEnabled: true
                                        cursorShape: Qt.WhatsThisCursor
                                    }
                                    ToolTip {
                                        objectName: "deliveryReceiptToolTip"
                                        visible: deliveryReceiptMouse.containsMouse
                                            && deliveryReceipt.visible
                                        text: root.deliveredLabel
                                        delay: 250
                                    }
                                }
                            }
                        }

                        Loader {
                            id: inlineMedia
                            objectName: "inlineMediaLoader"
                            active: !!(model.media && model.media.url
                                && model.media.preview
                                && (model.media.kind === "video"
                                    || model.media.kind === "audio"))
                            source: "InlineMedia.qml"
                            visible: status === Loader.Ready
                            onLoaded: {
                                item.mediaUrl = model.media.url
                                item.mediaKind = model.media.kind
                                item.mediaName = model.media.name || ""
                                item.mediaRef = String(
                                    model.replyAbleId || model.ref
                                    || model.messageId || "")
                                item.playbackController = root
                                item.playbackFile = model.media.playbackFile || ""
                                item.playbackError = model.media.playbackError || ""
                                item.poster = root._mediaThumb(model.media)
                                item.debugImages = root.debugImages
                                item.maxWidth = Math.min(
                                    root.width - 50
                                        - (model.outgoing
                                            ? root.receiptGutterWidth : 0),
                                    model.media.kind === "audio" ? 340 : 480)
                                item.maxHeight = Math.min(
                                    root.height - 80, 260)
                            }
                        }
                        Binding {
                            target: inlineMedia.item
                            property: "poster"
                            value: root._mediaThumb(model.media)
                            when: inlineMedia.status === Loader.Ready
                        }
                        Binding {
                            target: inlineMedia.item
                            property: "playbackFile"
                            value: model.media && model.media.playbackFile
                                ? model.media.playbackFile : ""
                            when: inlineMedia.status === Loader.Ready
                        }
                        Binding {
                            target: inlineMedia.item
                            property: "playbackError"
                            value: model.media && model.media.playbackError
                                ? model.media.playbackError : ""
                            when: inlineMedia.status === Loader.Ready
                        }

                        Loader {
                            id: mediaImageLoader
                            objectName: "mediaImageLoader"
                            width: parent.width
                            active: !!(model.media && model.media.url
                                && model.media.preview
                                && model.media.kind === "image"
                                && !model.mediaInlineShown
                                && !(model.mediaGallery
                                    && model.mediaGallery.length > 0))
                            sourceComponent: mediaImageComponent
                        }
                        Component {
                            id: mediaImageComponent
                            Item {
                                id: mediaImageRoot
                                property var previewBox: root._mediaBoxFor(
                                    model.media,
                                    model.outgoing
                                        ? root.receiptGutterWidth : 0)
                                width: mediaImageLoader.width
                                height: previewBox[1]
                                Image {
                                    id: mediaImage
                                    visible: !!(model.media
                                        && root._mediaThumb(model.media))
                                    width: previewBox[0]
                                    height: previewBox[1]
                                    source: root._mediaThumb(model.media)
                                    fillMode: Image.PreserveAspectFit
                                    asynchronous: true
                                    onStatusChanged: if (status === Image.Error)
                                        root._logImageError("media", source)
                                    MouseArea {
                                        anchors.fill: parent
                                        onClicked: chatBridge.openMedia(
                                            model.media.url || "", "image")
                                    }
                                }
                                Rectangle {
                                    id: mediaFallback
                                    objectName: "mediaFallback"
                                    visible: !!(model.media && model.media.url
                                        && !root._mediaThumb(model.media))
                                    width: previewBox[0]
                                    height: previewBox[1]
                                    radius: 6
                                    color: root.actionBgColor
                                    Image {
                                        anchors.horizontalCenter: parent.horizontalCenter
                                        y: 24
                                        width: 36
                                        height: 36
                                        source: root.mediaPlaceholder || ""
                                        fillMode: Image.PreserveAspectFit
                                        opacity: 0.55
                                    }
                                    Text {
                                        anchors.left: parent.left
                                        anchors.right: parent.right
                                        anchors.bottom: parent.bottom
                                        anchors.margins: 8
                                        text: model.media
                                            ? (model.media.name || "image") : ""
                                        color: root.mutedColor
                                        font.family: root.timeFontFamily
                                        font.pixelSize: Math.max(8, root.timeFontSize)
                                        elide: Text.ElideMiddle
                                        horizontalAlignment: Text.AlignHCenter
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: chatBridge.openMedia(
                                            model.media.url || "",
                                            model.media.kind || "file")
                                    }
                                }
                            }
                        }

                        Loader {
                            id: galleryLoader
                            objectName: "mediaGalleryLoader"
                            width: parent.width
                            property var galleryItems: model.mediaGallery || []
                            property string galleryRef: String(
                                model.replyAbleId || model.ref
                                || model.messageId || "")
                            active: !!(galleryItems
                                && galleryItems.length > 1)
                            height: status === Loader.Ready
                                ? item.implicitHeight : 0
                            sourceComponent: galleryComponent
                            onLoaded: {
                                item.galleryItems = galleryLoader.galleryItems
                                item.chatRef = galleryLoader.galleryRef
                            }
                            onGalleryItemsChanged: {
                                if (status === Loader.Ready && item)
                                    item.galleryItems = galleryItems
                            }
                            onGalleryRefChanged: {
                                if (status === Loader.Ready && item)
                                    item.chatRef = galleryRef
                            }
                        }
                        Component {
                            id: galleryComponent
                            Flow {
                                id: galleryFlow
                                objectName: "mediaGallery"
                                width: parent ? parent.width : 0
                                spacing: 4
                                property var galleryItems: []
                                property string chatRef: ""
                                Repeater {
                                    model: galleryFlow.galleryItems
                                    delegate: Item {
                                        id: galleryCell
                                        objectName: "mediaGalleryCell"
                                        required property var modelData
                                        required property int index
                                        property string thumbSource:
                                            modelData.thumbnailFile
                                            || modelData.thumbnail || ""
                                        property bool imageFailed: false
                                        onThumbSourceChanged: imageFailed = false
                                        width: Number(modelData.galleryWidth) || 120
                                        height: Number(modelData.galleryHeight) || 80
                                        Rectangle {
                                            anchors.fill: parent
                                            radius: 5
                                            color: root.actionBgColor
                                            visible: !galleryCell.thumbSource
                                                || galleryCell.imageFailed
                                            Image {
                                                anchors.centerIn: parent
                                                width: Math.min(36, parent.width - 8)
                                                height: width
                                                source: root.mediaPlaceholder || ""
                                                fillMode: Image.PreserveAspectFit
                                                opacity: 0.55
                                            }
                                        }
                                        Image {
                                            anchors.fill: parent
                                            source: galleryCell.thumbSource
                                            visible: !!galleryCell.thumbSource
                                                && !galleryCell.imageFailed
                                            sourceSize.width: galleryCell.width * 2
                                            fillMode: Image.PreserveAspectCrop
                                            asynchronous: true
                                            clip: true
                                            onStatusChanged: {
                                                if (status === Image.Error)
                                                    galleryCell.imageFailed = true
                                            }
                                        }
                                        Rectangle {
                                            id: galleryIndexBadge
                                            objectName: "mediaGalleryIndex"
                                            visible: galleryMouse.containsMouse
                                            z: 3
                                            anchors.top: parent.top
                                            anchors.right: parent.right
                                            anchors.topMargin: 5
                                            anchors.rightMargin: 5
                                            width: galleryIndexText.implicitWidth + 10
                                            height: 18
                                            radius: 9
                                            color: "#99000000"
                                            Text {
                                                id: galleryIndexText
                                                objectName: "mediaGalleryIndexText"
                                                anchors.centerIn: parent
                                                text: String(galleryCell.index + 1)
                                                color: "#ffffff"
                                                font.family: root.timeFontFamily
                                                font.pixelSize: Math.max(
                                                    9, root.timeFontSize)
                                                font.bold: true
                                            }
                                        }
                                        MouseArea {
                                            id: galleryMouse
                                            objectName: "mediaGalleryMouse"
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: {
                                                if (galleryFlow.chatRef) {
                                                    chatBridge.openLink(
                                                        "stanza:gallery:"
                                                        + encodeURIComponent(
                                                            galleryFlow.chatRef)
                                                        + "/" + galleryCell.index)
                                                } else {
                                                    chatBridge.openMedia(
                                                        modelData.url || "",
                                                        "image")
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        Item {
                            id: reactionSlot
                            objectName: "reactionSlot"
                            width: parent.width
                            height: root.reactionSlotHeight

                            Loader {
                                id: reactionsLoader
                                objectName: "reactionsLoader"
                                anchors.fill: parent
                                active: row.reactionsData.length > 0
                                sourceComponent: reactionsComponent
                            }
                        }
                        Component {
                            id: reactionsComponent
                            Flow {
                                width: reactionsLoader.width
                                height: reactionsLoader.height
                                clip: true
                                spacing: 4
                            Repeater {
                                model: row.reactionsData.slice(
                                    0, root.reactionChipLimit)
                                delegate: Rectangle {
                                    objectName: "reactionChip"
                                    height: root.reactionSlotHeight
                                    radius: 10
                                    width: chipText.implicitWidth + 10
                                    color: modelData.mine
                                        ? "#dbeafe" : "#f0f0f0"
                                    Text {
                                        id: chipText
                                        anchors.centerIn: parent
                                        text: modelData.emoji +
                                            (modelData.count > 1
                                                ? " " + modelData.count : "")
                                        font.family: root.emojiFontFamily
                                        font.pixelSize: Math.max(9,
                                            root.senderFontSize)
                                    }
                                    MouseArea {
                                        id: chipMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            var ref = encodeURIComponent(
                                                row.stableRef || "")
                                            var emoji = encodeURIComponent(
                                                modelData.emoji || "")
                                            chatBridge.openLink(
                                                modelData.mine
                                                    ? "stanza:unreact:" + ref +
                                                      "/" + emoji
                                                    : "stanza:react-like:" + ref +
                                                      "/" + emoji)
                                        }
                                        ToolTip {
                                            objectName: "reactionChipToolTip"
                                            visible: chipMouse.containsMouse
                                            text: modelData.title || modelData.emoji || ""
                                            delay: 400
                                        }
                                    }
                                }
                            }
                            Rectangle {
                                id: reactionMoreChip
                                objectName: "reactionMoreChip"
                                visible: row.reactionsData.length
                                    > root.reactionChipLimit
                                height: root.reactionSlotHeight
                                radius: 10
                                width: reactionMoreText.implicitWidth + 10
                                color: "#e8f0fe"
                                Text {
                                    id: reactionMoreText
                                    objectName: "reactionMoreText"
                                    anchors.centerIn: parent
                                    text: "+" + (row.reactionsData.length
                                        - root.reactionChipLimit)
                                    font.family: root.timeFontFamily
                                    font.pixelSize: Math.max(9,
                                        root.senderFontSize)
                                }
                                MouseArea {
                                    id: reactionMoreMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: chatBridge.openLink(
                                        "stanza:reactions:"
                                        + encodeURIComponent(
                                            row.stableRef || ""))
                                }
                                ToolTip {
                                    objectName: "reactionMoreToolTip"
                                    visible: reactionMoreMouse.containsMouse
                                    text: root.reactionMoreTooltip
                                    delay: 400
                                }
                            }
                            }
                        }

                        Loader {
                            id: quickLoader
                            objectName: "quickLoader"
                            width: parent.width
                            active: !!(row.quickData
                                && (row.quickData.responses
                                    || row.quickData.actions))
                            sourceComponent: quickComponent
                        }
                        Component {
                            id: quickComponent
                            Flow {
                                width: quickLoader.width
                                spacing: 6
                            Repeater {
                                model: (row.quickActive
                                    && row.quickData
                                    && row.quickData.responses)
                                    ? row.quickData.responses : []
                                delegate: Rectangle {
                                    height: 24; radius: 4
                                    width: quickText.implicitWidth + 12
                                    color: "#e8f0fe"
                                    Text { id: quickText; anchors.centerIn: parent
                                        text: modelData.label || modelData.value
                                        color: "#1a73e8"; font.pixelSize: 11 }
                                    MouseArea { anchors.fill: parent
                                        objectName: "quickResponseButton"
                                        onClicked: chatBridge.openLink(
                                            "stanza:quick:response/" +
                                            encodeURIComponent(
                                                row.quickRef || "") +
                                            "/" + encodeURIComponent(
                                                modelData.value || "") + "/" +
                                            encodeURIComponent(
                                                modelData.lang || "")) }
                                }
                            }

                            Repeater {
                                model: row.quickData
                                    ? (row.quickData.actions || []) : []
                                delegate: Rectangle {
                                    height: 24; radius: 4
                                    width: quickActionText.implicitWidth + 12
                                    color: "#f1f3f4"
                                    Text { id: quickActionText
                                        anchors.centerIn: parent
                                        text: modelData.label || modelData.id
                                        color: "#3c4043"; font.pixelSize: 11 }
                                    MouseArea { anchors.fill: parent
                                        objectName: "quickActionButton"
                                        onClicked: chatBridge.openLink(
                                            "stanza:quick:action/" +
                                            encodeURIComponent(
                                                row.quickRef || "") +
                                            "/" + encodeURIComponent(
                                                modelData.id || "")) }
                                }
                            }
                            }
                        }

                    }
                }
            }

        }

        onMovementStarted: {
            if (!root._programmatic && !root._pinning)
                root._stickBottom = false
        }
        onFlickStarted: {
            if (!root._programmatic && !root._pinning)
                root._stickBottom = false
        }

        onContentHeightChanged: {
            if (root._modelReplacing)
                return
            root._updateScrollMetrics()
            if (root._scrollExtent <= 0)
                root._acceptScrollExtent(true)
            else if (list.count <= root.materializeLimit
                     && list.contentHeight < root._scrollExtent - 0.5)
                root._acceptScrollExtent(false)
            else
                extentTimer.restart()
            var atBottom = root.atRealBottom()
            var nearBottom = list.contentY + list.height
                >= root._maxScrollY()
            if (root._stickBottom && nearBottom
                    && !root._pinning && !root._padChanging) {
                if (atBottom) {
                    if (root.debugBottom)
                        chatBridge.settleLog("pin-skip at-bottom h="
                            + list.contentHeight + " y=" + list.contentY
                            + " last=" + root.lastItemBottomPx
                            + " pad=" + root._bottomPad
                            + " count=" + list.count
                            + " extent=" + root._scrollExtent
                            + " lastVisible=" + root.lastVisibleIndex)
                } else {
                    root._schedulePin("content-height")
                }
            }
            if (root.selectionActive)
                root.applyVisibleSelection()
            root.sendVisibleRefs()
        }
        onCountChanged: {
            if (root._modelReplacing)
                return
            if (list.count <= 0) {
                root._bottomPad = 0
                root._scrollExtent = 0
                root._pinning = false
                root._padChanging = false
                root._followPending = false
                root._lastContentY = 0
                root._nearTopHit = false
            }
            Qt.callLater(function() {
                if (root)
                    root._acceptScrollExtent(false)
            })
            root._updateScrollMetrics()
            if (root._stickBottom)
                root._schedulePin("count")
            if (root.selectionActive)
                root.applyVisibleSelection()
            root.sendVisibleRefs()
        }

        onContentYChanged: {
            if (root._modelReplacing)
                return
            root._updateScrollMetrics()
            if (root._programmatic || root._pinning)
                return
            var realBottom = root.atRealBottom()
            if (contentY < root._lastContentY)
                root._stickBottom = false
            root._lastContentY = contentY
            root._checkUnreadDividerPassed()
            if (root.selectionActive)
                root.applyVisibleSelection()
            var near = contentY <= 24
            if (!near && root._nearTopHit) {
                if (root.debugBottom)
                    chatBridge.nearLog("reset y=" + contentY
                        + " programmatic=" + root._programmatic
                        + " pinning=" + root._pinning)
                root._nearTopHit = false
            }
            var staleBottom = realBottom
                && (!root.lastItemReady
                    || root.lastItemBottomPx < contentY - 0.5
                    || root.lastItemBottomPx > contentY + height + 2
                    || (root.lastVisibleIndex >= 0
                        && root.lastVisibleIndex < list.count - 1))
            if (!root.scrollSuspended && !root.anchorRestorePending) {
                if (realBottom && !staleBottom) {
                    root._stickBottom = true
                    if (root._bottomUserRequested
                            && !root.bottomLocked && !root._bottomHit) {
                        root._bottomHit = true
                        chatBridge.atBottom()
                    }
                } else {
                    root._bottomHit = false
                    if (staleBottom && !root._bottomRevalidatePending
                            && !root._pinning && !root._padChanging) {
                        root._bottomRevalidatePending = true
                        Qt.callLater(function() {
                            if (!root)
                                return
                            root._bottomRevalidatePending = false
                            if (!root._pinning && root.atRealBottom())
                                root._scrollToLastItem("stale-bottom")
                        })
                    }
                }
            }
            root._refreshAtBottom()
            chatBridge.scrollState(contentY, contentHeight, height)
            root.sendVisibleRefs()
        }

        Component.onCompleted: {
            root._acceptScrollExtent(true)
            root.sendVisibleRefsNow()
            chatBridge.settled()
        }
    }

    Rectangle {
        id: scrollTrack
        objectName: "scrollTrack"
        anchors.top: list.top
        anchors.bottom: list.bottom
        anchors.right: parent.right
        anchors.rightMargin: 2
        width: 10
        color: "transparent"
        visible: root.scrollBarSize < 0.999
        z: 5

        Rectangle {
            id: scrollThumb
            width: parent.width
            radius: width / 2
            color: root.mutedColor
            opacity: scrollMouse.pressed ? 0.95 : 0.7
            height: Math.max(20, Math.min(parent.height,
                parent.height * root.scrollBarSize))
            y: Math.max(0, Math.min(parent.height - height,
                root.scrollBarPosition * (parent.height - height)))
        }

        MouseArea {
            id: scrollMouse
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton
            property real pressY: 0
            property real pressContentY: 0
            property bool dragging: false
            onPressed: function(mouse) {
                root._lastUserScrollAt = Date.now()
                if (mouse.y >= scrollThumb.y
                        && mouse.y <= scrollThumb.y + scrollThumb.height) {
                    dragging = true
                    pressY = mouse.y
                    pressContentY = list.contentY
                } else {
                    var direction = mouse.y < scrollThumb.y ? -1 : 1
                    root._scrollToY(list.contentY
                        + direction * list.height * 0.9)
                    if (list.contentY <= 1)
                        root._triggerNearTop("thumb")
                }
            }
            onPositionChanged: function(mouse) {
                if (!dragging || !pressed)
                    return
                root._lastUserScrollAt = Date.now()
                var available = scrollTrack.height - scrollThumb.height
                if (available <= 0)
                    return
                var fraction = (mouse.y - pressY) / available
                root._scrollToY(pressContentY
                    + fraction * root._maxScrollY())
                if (list.contentY <= 1)
                    root._triggerNearTop("thumb")
                if (root.atRealBottom())
                    root._bottomUserRequested = true
            }
            onReleased: {
                if (!dragging)
                    return
                dragging = false
                if (list.contentY <= 1)
                    root._triggerNearTop("thumb")
                if (root.atRealBottom()) {
                    root._bottomUserRequested = true
                    if (!root._bottomHit && !root._pinning)
                        Qt.callLater(root.reportBottomIfAtEnd)
                }
            }
        }
    }

    Text {
        id: typingMetrics
        visible: false
        width: Math.max(0, list ? list.width - 20 : 0)
        text: root.typingText
        font.family: root.bodyFontFamily
        font.pixelSize: Math.max(9, root.senderFontSize)
        elide: Text.ElideRight
    }

    Text {
        id: timeReserveMetrics
        visible: false
        text: "8888-88-88 88:88:88"
        font.family: root.timeFontFamily
        font.pixelSize: Math.max(8, root.timeFontSize)
    }

    Text {
        id: receiptEyeMetrics
        visible: false
        text: "\uD83D\uDC41"
        font.family: root.emojiFontFamily || root.bodyFontFamily
        font.pixelSize: Math.max(8, root.timeFontSize)
    }

    Text {
        id: receiptCheckMetrics
        visible: false
        text: "\u2713"
        font.family: root.timeFontFamily
        font.pixelSize: Math.max(8, root.timeFontSize)
    }

    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 16
        spacing: 8
        z: 10

        Rectangle {
            visible: root.mentionCount > 0
            width: Math.max(root.fabSize, mentionText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: mentionText; anchors.centerIn: parent
                text: "@" + (root.mentionCount > 99 ? " 99+" : " " + root.mentionCount)
                color: "#555"; font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.mention() }
        }

        Rectangle {
            visible: (root.unseenCount > 0 || root.scrolledUp)
                && !root.atBottom
            width: Math.max(root.fabSize, jumpText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: jumpText; anchors.centerIn: parent
                text: root.unseenCount > 0
                    ? ("▼" + (root.unseenCount > 99
                        ? " 99+" : " " + root.unseenCount))
                    : "▼"
                color: "#555"
                font.family: root.emojiFontFamily
                font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.jumpClickedRequest() }
        }

        Rectangle {
            visible: root.reactionCount > 0
            width: Math.max(root.fabSize, reactionText.implicitWidth + 12)
            height: root.fabSize
            radius: root.fabSize / 2
            color: "#ececec"
            Text { id: reactionText; anchors.centerIn: parent
                text: "♥" + (root.reactionCount > 99 ? " 99+" : " " + root.reactionCount)
                color: "#c0392b"
                font.family: root.emojiFontFamily
                font.pixelSize: 20 }
            MouseArea { anchors.fill: parent; onClicked: chatBridge.reaction() }
        }
    }
}
