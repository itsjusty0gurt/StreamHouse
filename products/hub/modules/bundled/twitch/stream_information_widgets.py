"""Presentation helpers owned by the Twitch Stream Information dock."""
from collections import OrderedDict
from html import escape

from PySide6.QtCore import QByteArray, QBuffer, QEvent, QIODevice, QObject, QPoint, QRect, QSize, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QImageReader, QPainter, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QListWidget, QListWidgetItem, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)


def plain_label(text=""):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class WrappingCheckCaption(QLabel):
    """Retain the normal clickable caption without a checkbox's long minimum width."""
    def __init__(self, text, check):
        super().__init__(text)
        self._check = check
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setBuddy(check)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self._check.click()
        super().mouseReleaseEvent(event)


def category_art_url(template):
    url = QUrl(template.replace("{width}", "80").replace("{height}", "112"))
    if (
        url.isValid() and url.scheme() == "https" and url.host() == "static-cdn.jtvnw.net"
        and url.port() in (-1, 443) and not url.userInfo() and not url.hasQuery()
        and not url.hasFragment() and url.path().startswith("/ttv-boxart/")
    ):
        return url.toString()
    return ""


class CategoryArtwork(QObject):
    """Bounded, asynchronous public CDN artwork; never sends Twitch credentials."""
    ready = Signal(str)
    MAX_BYTES = 256 * 1024

    def __init__(self, parent):
        super().__init__(parent)
        self._network = None
        self._cache = OrderedDict()
        self._pending = {}
        self._urls = set()
        self._closed = False
        self.fallback = QPixmap(40, 56)
        self.fallback.fill(QColor("#303034"))
        painter = QPainter(self.fallback)
        painter.setPen(QColor("#adadb8"))
        painter.drawText(self.fallback.rect(), Qt.AlignmentFlag.AlignCenter, "—")
        painter.end()

    def request(self, url):
        if self._closed or not url or url in self._cache or url in self._urls or len(self._pending) >= 24:
            return
        if self._network is None:
            self._network = QNetworkAccessManager(self)
            self._network.finished.connect(self._finished)
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(6000)
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        reply = self._network.get(request)
        reply.setReadBufferSize(self.MAX_BYTES + 1)
        self._pending[reply] = url
        self._urls.add(url)

    def pixmap(self, url):
        if url in self._cache:
            self._cache.move_to_end(url)
            return self._cache[url] or self.fallback
        return self.fallback

    @Slot(QNetworkReply)
    def _finished(self, reply):
        url = self._pending.pop(reply, "")
        self._urls.discard(url)
        if not url or self._closed:
            reply.deleteLater()
            return
        pixmap = None
        if (
            reply.error() == QNetworkReply.NetworkError.NoError
            and reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == 200
            and 0 < reply.bytesAvailable() <= self.MAX_BYTES
        ):
            data = QByteArray(reply.readAll())
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            reader = QImageReader(buffer)
            size = reader.size()
            if size.isValid() and 0 < size.width() <= 512 and 0 < size.height() <= 512:
                reader.setScaledSize(size.scaled(QSize(80, 112), Qt.AspectRatioMode.KeepAspectRatio))
                image = reader.read()
                if not image.isNull():
                    pixmap = QPixmap.fromImage(image)
        reply.deleteLater()
        self._cache[url] = pixmap
        if len(self._cache) > 64:
            self._cache.popitem(last=False)
        self.ready.emit(url)

    def shutdown(self):
        self._closed = True
        for reply in tuple(self._pending):
            reply.abort()


def dropdown_geometry(anchor, bounds, desired_height):
    """Place in logical screen pixels, including displays with negative origins."""
    width = min(max(220, anchor.width()), 420, bounds.width())
    x = max(bounds.left(), min(anchor.left(), bounds.right() - width + 1))
    lower = max(bounds.top(), min(anchor.bottom() + 3, bounds.bottom() + 1))
    upper = max(bounds.top(), min(anchor.top() - 2, bounds.bottom() + 1))
    below = bounds.bottom() + 1 - lower
    above = upper - bounds.top()
    if below < desired_height and above > below:
        height = min(desired_height, above)
        return QRect(x, upper - height, width, height)
    return QRect(x, lower, width, min(desired_height, below))


class CategoryAutocomplete(QObject):
    search_requested = Signal(int, str)
    selected = Signal(object)
    DEBOUNCE_MS = 275
    MAX_RESULTS = 10
    ROW_HEIGHT = 42

    def __init__(self, field, artwork):
        super().__init__(field)
        self.field = field
        self.artwork = artwork
        self.generation = 0
        self.active = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.DEBOUNCE_MS)
        self._timer.timeout.connect(self._search)
        self.popup = None
        self.artwork.ready.connect(self._art_changed)
        self.field.textEdited.connect(self._edited)
        self.field.installEventFilter(self)

    def _make_popup(self):
        popup = QListWidget(self.field)
        popup.setObjectName("twitchCategoryAutocomplete")
        popup.setAccessibleName("Twitch category suggestions")
        popup.setWindowFlags(
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        popup.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        popup.setTextElideMode(Qt.TextElideMode.ElideRight)
        popup.setIconSize(QSize(25, 35))
        popup.setUniformItemSizes(True)
        popup.itemClicked.connect(self._choose)
        self.popup = popup

    def _edited(self, _text):
        self.dismiss()
        if not self.field.text().strip():
            return
        self.active = True
        QApplication.instance().installEventFilter(self)
        self._timer.start()

    def dismiss(self):
        if self.active:
            QApplication.instance().removeEventFilter(self)
        self.active = False
        self.generation += 1
        self._timer.stop()
        if self.popup is not None:
            self.popup.hide()
            self.popup.clear()

    def accepts(self, generation):
        return self.active and self.generation == generation and self.field.isVisible() and self.field.isEnabled()

    def _search(self):
        if self.accepts(self.generation):
            self.show_results(self.generation, (), "Searching Twitch…")
            self.search_requested.emit(self.generation, self.field.text().strip())

    def show_results(self, generation, results, message=""):
        if not self.accepts(generation):
            return
        if self.popup is None:
            self._make_popup()
        self.popup.clear()
        for category in results[:self.MAX_RESULTS]:
            url = category_art_url(category.art_url)
            item = QListWidgetItem(QIcon(self.artwork.pixmap(url)), category.name)
            item.setData(Qt.ItemDataRole.UserRole, category)
            item.setData(Qt.ItemDataRole.UserRole + 1, url)
            item.setSizeHint(QSize(0, self.ROW_HEIGHT))
            self.popup.addItem(item)
            self.artwork.request(url)
        if not self.popup.count():
            item = QListWidgetItem(message or "No matching categories.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setSizeHint(QSize(0, 26))
            self.popup.addItem(item)
        self._position()
        if self.popup.height() > 0:
            self.popup.show()

    def _art_changed(self, url):
        if self.popup is None:
            return
        icon = QIcon(self.artwork.pixmap(url))
        for index in range(self.popup.count()):
            item = self.popup.item(index)
            if item.data(Qt.ItemDataRole.UserRole + 1) == url:
                item.setIcon(icon)

    def _position(self):
        origin = self.field.mapToGlobal(QPoint())
        anchor = QRect(origin, self.field.size())
        screen = QApplication.screenAt(anchor.center()) or self.field.screen()
        if screen is not None:
            height = sum(self.popup.item(row).sizeHint().height() for row in range(self.popup.count())) + 2 * self.popup.frameWidth()
            self.popup.setGeometry(dropdown_geometry(anchor, screen.availableGeometry(), height))

    def _choose(self, item):
        value = item.data(Qt.ItemDataRole.UserRole)
        if self.accepts(self.generation) and value is not None:
            self.dismiss()
            self.field.clear()
            self.selected.emit(value)

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.field:
            if kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape,
            ):
                if kind == QEvent.Type.ShortcutOverride:
                    event.accept()
                elif event.key() == Qt.Key.Key_Escape:
                    self.dismiss()
                return True
            if kind in (QEvent.Type.FocusOut, QEvent.Type.Hide) or (kind == QEvent.Type.EnabledChange and not self.field.isEnabled()):
                self.dismiss()
        visible = self.popup is not None and self.popup.isVisible()
        if self.active and kind == QEvent.Type.ApplicationDeactivate:
            self.dismiss()
        if self.active and kind == QEvent.Type.MouseButtonPress:
            point = event.globalPosition().toPoint()
            field_rect = QRect(self.field.mapToGlobal(QPoint()), self.field.size())
            if not field_rect.contains(point) and not (visible and self.popup.geometry().contains(point)):
                self.dismiss()
        if self.active and visible and isinstance(watched, QWidget) and (
            kind in (QEvent.Type.Move, QEvent.Type.Resize) and (watched is self.field or watched.isAncestorOf(self.field))
        ):
            self._position()
        return False


class CategoryCover(QLabel):
    def __init__(self):
        super().__init__()
        self.setFixedSize(34, 47)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_art(self, pixmap):
        self.setPixmap(pixmap.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation))


class PublishedInformationCard(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("publishedStreamInformation")
        self.setStyleSheet(
            "QFrame#publishedStreamInformation { background:#242427; border:1px solid #3c3c42;"
            "border-top:3px solid #bf94ff; border-radius:6px; }"
            "QFrame#publishedStreamInformation QLabel { background:transparent; border:none; }"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 6)
        layout.setSpacing(3)
        self.heading = plain_label()
        self.heading.setStyleSheet("color:#bf94ff; font-weight:600;")
        self.title = plain_label()
        self.title.setStyleSheet("font-weight:600;")
        layout.addWidget(self.heading)
        layout.addWidget(self.title)
        category = QHBoxLayout()
        category.setSpacing(6)
        self.cover = CategoryCover()
        category.addWidget(self.cover)
        self.category = plain_label()
        category.addWidget(self.category, 1)
        layout.addLayout(category)
        self.details = plain_label()
        self.classification = plain_label()
        layout.addWidget(self.details)
        layout.addWidget(self.classification)

    def set_art(self, pixmap):
        self.cover.set_art(pixmap)

    def show_values(self, data, fresh, language, classifications):
        self.setVisible(data is not None)
        if data is None:
            for label in (self.heading, self.title, self.category, self.details, self.classification):
                label.clear()
            self.details.setToolTip("")
            self.cover.clear()
            return
        self.heading.setText("Published on Twitch" if fresh else "Last verified on Twitch")
        self.title.setText(f"Title: {data.title or '—'}")
        self.category.setText(f"Category: {data.category.name or '—'}")
        self.details.setText(f"Language: {language or '—'}  ·  Tags: {len(data.tags)}")
        self.details.setToolTip(f"<qt>{escape(', '.join(data.tags))}</qt>" if data.tags else "")
        self.classification.setText(f"Classification: {classifications or 'None'}")


class _TagFlow(QLayout):
    def __init__(self, parent):
        super().__init__(parent)
        self.items = []
        self.setSpacing(4)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, index):
        return self.items[index] if 0 <= index < len(self.items) else None

    def takeAt(self, index):
        return self.items.pop(index) if 0 <= index < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def minimumSize(self):
        return QSize(0, 0)

    def sizeHint(self):
        return QSize(160, self.heightForWidth(160))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, place):
        x, y, row = rect.x(), rect.y(), 0
        for item in self.items:
            hint = item.sizeHint()
            width = min(hint.width(), rect.width())
            if x > rect.x() and x + width > rect.x() + rect.width():
                x, y, row = rect.x(), y + row + self.spacing(), 0
            if place:
                item.setGeometry(QRect(x, y, width, hint.height()))
            x += width + self.spacing()
            row = max(row, hint.height())
        return y + row - rect.y()


class TagCards(QWidget):
    removed = Signal(str)

    def __init__(self):
        super().__init__()
        self._flow = _TagFlow(self)
        self.tags = ()
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def heightForWidth(self, width):
        return self._flow.heightForWidth(width)

    def set_tags(self, tags):
        if tags == self.tags:
            return
        self.tags = tags
        while (item := self._flow.takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()
        for tag in tags:
            card = QFrame(self)
            card.setObjectName("streamTagCard")
            card.setStyleSheet(
                "QFrame#streamTagCard { background:#242427; border:1px solid #3c3c42; border-radius:6px; }"
                "QFrame#streamTagCard QLabel { background:transparent; border:none; }"
            )
            row = QHBoxLayout(card)
            row.setContentsMargins(6, 1, 3, 1)
            row.setSpacing(4)
            label = _TagLabel(tag)
            row.addWidget(label)
            remove = QToolButton(card)
            remove.setText("×")
            remove.setAccessibleName(f"Remove tag {tag}")
            remove.clicked.connect(lambda _checked=False, value=tag: self.removed.emit(value))
            row.addWidget(remove)
            self._flow.addWidget(card)
            card.show()
        self.updateGeometry()


class _TagLabel(QLabel):
    def __init__(self, value):
        super().__init__(value)
        self._value = value
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(f"<qt>{escape(value)}</qt>")

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self._value), super().sizeHint().height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        text = self.fontMetrics().elidedText(self._value, Qt.TextElideMode.ElideRight, self.width())
        if text != self.text():
            self.setText(text)
