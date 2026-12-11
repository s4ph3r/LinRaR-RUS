"""Smaller dialogs: archive info, comment editor, find, settings, help, about."""

from __future__ import annotations

import os

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QFont, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...core.models import ArchiveInfo, format_size, format_size_short
from ...core import elevation, filetypes, tools
from ...core.registry import REGISTRY
from ...core import settings as settings_module
from ...core.settings import SETTINGS
from ... import version as version_module
from ...version import REPOSITORY_URL, WEBSITE_URL
from .. import icons, policy, theme

AUTHOR = "Surya"
PORTFOLIO = "https://surya.is-a.dev/"
#: LinRAR's own home on the web, and where its source lives.  Both are shown
#: in About and are the two links the README points at.
WEBSITE = WEBSITE_URL
REPOSITORY = REPOSITORY_URL
#: This build is the Russian fork of LinRAR; the About box links
#: people to its repository.
FORK = "https://github.com/s4ph3r/LinRaR-RUS"


class InfoDialog(QDialog):
    """"Информация об архиве": WinRAR's Ctrl+I property sheet."""

    def __init__(self, parent, info: ArchiveInfo) -> None:
        super().__init__(parent)
        self.setWindowTitle("Информация об архиве")
        self.setWindowIcon(icons.icon("info"))
        self.resize(460, 430)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        header = QHBoxLayout()
        icon_label = QLabel()
        icon_label.setPixmap(icons.pixmap("archive", 48))
        header.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)
        name = QLabel(f"<b>{os.path.basename(info.path)}</b>")
        name.setWordWrap(True)
        header.addWidget(name, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)

        try:
            physical = os.path.getsize(info.path)
        except OSError:
            physical = 0

        group = QGroupBox("Общая информация")
        form = QFormLayout(group)
        form.setSpacing(4)
        form.addRow("Полный путь", _wrapped(os.path.dirname(info.path) or "/"))
        form.addRow("Формат архива", QLabel(info.format.label))
        form.addRow("Подробно", QLabel(info.detail_line or "-"))
        form.addRow("Размер архива", QLabel(f"{format_size(physical)} байт"))
        form.addRow(
            "Общий размер", QLabel(f"{format_size(info.total_size)} байт")
        )
        form.addRow(
            "Упакованный размер", QLabel(f"{format_size(info.total_packed)} байт")
        )
        form.addRow("Коэффициент сжатия", QLabel(f"{info.ratio}%"))
        form.addRow("Файлов", QLabel(str(info.file_count)))
        form.addRow("Папок", QLabel(str(info.folder_count)))
        layout.addWidget(group)

        flags = QGroupBox("Свойства")
        flags_layout = QVBoxLayout(flags)
        flags_layout.setSpacing(2)
        for label, value in (
            ("Solid-архив", info.solid),
            ("Locked", info.locked),
            ("Запись восстановления", info.recovery_record),
            ("Зашифрованные имена файлов", info.encrypted_headers),
            ("Содержит зашифрованные файлы", info.has_encrypted_entries),
            ("Том (часть набора)", info.volume),
            ("Самораспаковывающийся (SFX)", info.sfx),
        ):
            check = QCheckBox(label)
            check.setChecked(bool(value))
            check.setEnabled(False)
            flags_layout.addWidget(check)
        layout.addWidget(flags)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class CommentDialog(QDialog):
    """Read or replace an archive comment."""

    def __init__(self, parent, archive_name: str, comment: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Комментарий - {os.path.basename(archive_name)}")
        self.setWindowIcon(icons.icon("comment"))
        self.resize(520, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        layout.addWidget(QLabel("Комментарий архива"))

        self.editor = QPlainTextEdit(comment)
        self.editor.setFont(QFont("monospace", 9))
        layout.addWidget(self.editor, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def comment(self) -> str:
        return self.editor.toPlainText()


class ViewerDialog(QDialog):
    """The built-in viewer, which tries to show the file rather than its bytes.

    A viewer that answers every file with a hex dump is a viewer nobody opens
    twice.  This one asks :mod:`linrar.core.filetypes` what it is holding and
    shows the most useful thing it can:

    * **text and source** as text, in whatever encoding it turns out to be;
    * **images** as images, scaled to fit;
    * **Word, PowerPoint, Excel, OpenDocument and EPUB** as their text; those
      are all ZIP containers full of XML, and the text can be lifted out of
      them with nothing but the standard library;
    * **archives** with an offer to open them in LinRAR proper;
    * and everything genuinely opaque as a hex dump, but with the file named
      and identified above it, and the desktop's own application one button
      away, rather than as an unexplained wall of hex.

    The raw bytes are always reachable through **View as hex**, because
    sometimes the hex is exactly what somebody came for.
    """

    #: Past this, the text view is the wrong tool and says so rather than
    #: locking the interface up laying out a hundred megabytes of one line.
    MAX_TEXT = 8 * 1024 * 1024

    def __init__(self, parent, name: str, data: bytes, path: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Просмотр - {name}")
        self.setWindowIcon(icons.icon("view"))
        self.resize(760, 560)

        self.name = name
        self.data = data
        #: Where the file is on disk, when it is anywhere: an archive member
        #: has been unpacked to a temporary folder by the time it gets here,
        #: which is what makes "open with another application" possible.
        self.path = path
        self.file_type = filetypes.identify(name=name, data=data)
        #: Set when the user asks for the archive to be opened; the main
        #: window reads it after exec() returns.
        self.open_as_archive = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addLayout(self._header())
        layout.addLayout(self._view_modes())

        self.pages = QStackedWidget()
        self.text_view = self._text_view()
        self.image_view, self.image_label = self._image_view()
        self.pages.addWidget(self.text_view)
        self.pages.addWidget(self.image_view)
        layout.addWidget(self.pages, 1)

        self.note = QLabel()
        self.note.setObjectName("Hint")
        self.note.setWordWrap(True)
        self.note.setVisible(False)
        layout.addWidget(self.note)

        layout.addWidget(self._buttons())
        self._show_best()

    # -- construction ------------------------------------------------------

    def _header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(icons.pixmap(_VIEWER_ICONS.get(self.file_type.kind,
                                                      "file"), 32))
        icon.setFixedSize(36, 36)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)

        text = QVBoxLayout()
        text.setSpacing(1)
        title = QLabel(self.name)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        title.setTextFormat(Qt.TextFormat.PlainText)
        subtitle = QLabel(
            f"{self.file_type.label}, {format_size_short(len(self.data))}"
        )
        subtitle.setObjectName("Hint")
        text.addWidget(title)
        text.addWidget(subtitle)
        row.addLayout(text, 1)
        return row

    def _text_view(self) -> QPlainTextEdit:
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setFont(QFont("monospace", 9))
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        return view

    def _image_view(self):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        area.setWidget(label)
        return area, label

    def _view_modes(self) -> QHBoxLayout:
        """How to look at it, as distinct from what to do with it.

        These are not dialog buttons and do not belong beside Close: they
        change the view, the way a tab does.
        """
        row = QHBoxLayout()
        row.setSpacing(4)
        self.btn_text = QPushButton("Просмотр как &текст")
        self.btn_hex = QPushButton("Просмотр как &hex")
        for button in (self.btn_text, self.btn_hex):
            button.setFlat(True)
            button.setCheckable(True)
            row.addWidget(button)
        self.btn_text.clicked.connect(self._show_text)
        self.btn_hex.clicked.connect(self._show_hex)
        row.addStretch(1)
        return row

    def _buttons(self) -> QDialogButtonBox:
        box = QDialogButtonBox()
        self.btn_open = box.addButton("&Открыть в...",
                                      QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_archive = box.addButton("Открыть в &LinRAR",
                                         QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_save = box.addButton("&Сохранить копию...",
                                      QDialogButtonBox.ButtonRole.ActionRole)
        close = box.addButton(QDialogButtonBox.StandardButton.Close)

        self.btn_open.clicked.connect(self._open_externally)
        self.btn_archive.clicked.connect(self._open_in_linrar)
        self.btn_save.clicked.connect(self._save_as)
        close.clicked.connect(self.reject)

        self.btn_open.setIcon(icons.icon("view"))
        self.btn_archive.setIcon(icons.icon("archive-small"))
        self.btn_open.setEnabled(bool(self.path))
        self.btn_archive.setVisible(
            self.file_type.kind in (filetypes.Kind.ARCHIVE,
                                    filetypes.Kind.DOCUMENT)
            and bool(self.path)
        )
        return box

    # -- deciding what to show --------------------------------------------

    def _show_best(self) -> None:
        """Show the most useful view this file has, and say so when there is none."""
        kind = self.file_type.kind

        if kind is filetypes.Kind.IMAGE and self._show_image():
            return

        if kind is filetypes.Kind.DOCUMENT:
            text = filetypes.document_text(data=self.data)
            if text:
                self._mode(text=True)
                self._set_text(text)
                self._say(
                    f"Текст этого {self.file_type.label}. Форматирование, "
                    "изображения и разметка не отображаются; \"Открыть с помощью...\" открывает "
                    "его приложению, которому он принадлежит."
                )
                return

        if kind is filetypes.Kind.PDF:
            self._show_hex()
            self._say(
                "LinRAR не отображает страницы PDF. \"Open with...\" hands it "
                "to your PDF reader; the bytes are shown here."
            )
            return

        if kind is filetypes.Kind.ARCHIVE:
            self._show_hex()
            self._say(
                f"Это {_article(self.file_type.label)}. "
                f"\"Открыть в LinRAR\" открывает его как архив."
                if self.path else
                f"Это {_article(self.file_type.label)}."
            )
            return

        if self.file_type.viewable_as_text or filetypes._looks_textual(self.data):
            self._show_text()
            return

        self._show_hex()
        self._say(
            f"Нет читаемого содержимого для {_article(self.file_type.label)}, "
            "поэтому показаны его байты."
            + (" \"Открыть с помощью...\" передаёт его приложению, которое им владеет."
               if self.path else "")
        )

    def _show_image(self) -> bool:
        pixmap = QPixmap()
        if not pixmap.loadFromData(self.data) or pixmap.isNull():
            return False
        self._pixmap = pixmap
        self._fit_image()
        self.pages.setCurrentWidget(self.image_view)
        self.btn_text.setChecked(False)
        self.btn_hex.setChecked(False)
        self._say(f"{pixmap.width()} x {pixmap.height()} pixels, "
                  f"{self.file_type.label}")
        return True

    def _fit_image(self) -> None:
        pixmap = getattr(self, "_pixmap", None)
        if pixmap is None:
            return
        room = self.pages.size()
        if pixmap.width() > room.width() or pixmap.height() > room.height():
            pixmap = pixmap.scaled(
                room, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        self.image_label.setPixmap(pixmap)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.pages.currentWidget() is self.image_view:
            self._fit_image()

    def _set_text(self, text: str) -> None:
        if len(text) > self.MAX_TEXT:
            text = text[:self.MAX_TEXT] + "\n\n... (truncated)"
        self.text_view.setPlainText(text)
        self.pages.setCurrentWidget(self.text_view)

    def _show_text(self) -> None:
        self._mode(text=True)
        if self.file_type.kind is filetypes.Kind.DOCUMENT:
            extracted = filetypes.document_text(data=self.data)
            if extracted:
                self._set_text(extracted)
                return
        self._set_text(filetypes.decode(self.data))
        self.note.setVisible(False)

    def _show_hex(self) -> None:
        self._mode(text=False)
        self._set_text(filetypes.hex_dump(self.data))

    def _mode(self, text: bool) -> None:
        self.btn_text.setChecked(text)
        self.btn_hex.setChecked(not text)

    def _say(self, message: str) -> None:
        self.note.setText(message)
        self.note.setVisible(bool(message))

    # -- the buttons -------------------------------------------------------

    def _open_externally(self) -> None:
        if not self.path:
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(self.path)):
            QMessageBox.information(
                self, "LinRAR",
                f"Ни одно приложение в этой системе не предложило открыть "
                f"{os.path.basename(self.path)}.",
            )

    def _open_in_linrar(self) -> None:
        self.open_as_archive = True
        self.accept()

    def _save_as(self) -> None:
        target, _filter = QFileDialog.getSaveFileName(
            self, "Сохранить копию", os.path.join(os.path.expanduser("~"), self.name)
        )
        if not target:
            return
        try:
            with open(target, "wb") as handle:
                handle.write(self.data)
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось сохранить.\n\n{exc}")


#: Which icon stands for each kind of file at the top of the viewer.
_VIEWER_ICONS = {
    filetypes.Kind.ARCHIVE: "archive",
    filetypes.Kind.DOCUMENT: "info",
    filetypes.Kind.PDF: "info",
    filetypes.Kind.IMAGE: "view",
    filetypes.Kind.TEXT: "comment",
    filetypes.Kind.EXECUTABLE: "settings",
}


def _article(label: str) -> str:
    """"a ZIP archive" / "an Ogg media file": for a sentence, not a table."""
    lowered = label[:1].lower() + label[1:]
    return f"{'an' if lowered[:1] in 'aeiou' else 'a'} {lowered}"


class FindDialog(QDialog):
    """"Найти файлы": filters the current listing by a name mask."""

    def __init__(self, parent, in_archive: bool) -> None:
        super().__init__(parent)
        self.setWindowTitle("Найти файлы")
        self.setWindowIcon(icons.icon("find"))
        self.resize(420, 200)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        form = QFormLayout()
        self.mask_edit = QLineEdit(str(SETTINGS.get("find/mask") or "*.*"))
        self.mask_edit.setToolTip("Маска имени файла, напр.  *.log  или  report*")
        form.addRow("Имена файлов для поиска", self.mask_edit)
        self.text_edit = QLineEdit(str(SETTINGS.get("find/text") or ""))
        self.text_edit.setPlaceholderText("(необязательно) текст внутри файлов")
        self.text_edit.setToolTip(
            "Оставьте пустым, чтобы фильтровать список по имени.\n"
            "Заполните его, и LinRAR читает сами файлы и сообщает "
            "every line that contains this text."
        )
        form.addRow("Искомый текст", self.text_edit)
        layout.addLayout(form)

        self.case_check = QCheckBox("Учитывать регистр")
        self.case_check.setChecked(bool(SETTINGS.get("find/case_sensitive")))
        layout.addWidget(self.case_check)

        self.recurse_check = QCheckBox("Искать в подпапках")
        self.recurse_check.setChecked(bool(SETTINGS.get("find/recurse")))
        self.recurse_check.setEnabled(not in_archive)
        if in_archive:
            self.recurse_check.setChecked(True)
            self.recurse_check.setToolTip(
                "Весь архив просматривается, где бы ни находился файл."
            )
        layout.addWidget(self.recurse_check)

        self.scope_label = QLabel()
        self.scope_label.setObjectName("Hint")
        self.scope_label.setWordWrap(True)
        self._in_archive = in_archive
        self.text_edit.textChanged.connect(self._describe_scope)
        self.recurse_check.toggled.connect(self._describe_scope)
        self._describe_scope()
        layout.addWidget(self.scope_label)

        layout.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Найти")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _describe_scope(self) -> None:
        """Say what pressing Find will actually do, before it is pressed."""
        where = (
            "открытый архив" if self._in_archive
            else ("эту папку и всё её содержимое"
                  if self.recurse_check.isChecked() else "эту папку")
        )
        if self.text_edit.text():
            self.scope_label.setText(
                f"Читает подходящие файлы в {where} и показывает каждую строку, "
                "that contains the text."
            )
        else:
            self.scope_label.setText(
                f"Фильтрует список до подходящих имён в {where}. "
                "F5 сбрасывает фильтр."
            )

    def _accept(self) -> None:
        SETTINGS.set("find/mask", self.mask_edit.text().strip() or "*")
        SETTINGS.set("find/case_sensitive", self.case_check.isChecked())
        SETTINGS.set("find/text", self.text_edit.text())
        if self.recurse_check.isEnabled():
            SETTINGS.set("find/recurse", self.recurse_check.isChecked())
        SETTINGS.sync()
        self.accept()

    @property
    def mask(self) -> str:
        return self.mask_edit.text().strip() or "*"

    @property
    def text(self) -> str:
        return self.text_edit.text()

    @property
    def case_sensitive(self) -> bool:
        return self.case_check.isChecked()

    @property
    def recurse(self) -> bool:
        return self.recurse_check.isChecked()

    def query(self):
        """This dialog's answer, as the search module wants it."""
        from ...core.search import SearchQuery

        return SearchQuery(
            mask=self.mask,
            text=self.text,
            case_sensitive=self.case_sensitive,
            recurse=self.recurse,
        )


class SettingsDialog(QDialog):
    """A trimmed version of WinRAR's Options > Settings."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle("Параметры")
        self.setWindowIcon(icons.icon("app"))
        self.resize(560, 560)

        #: Filled in by the tab builders: every key an administrator locked.
        self.locked: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._general_tab(), "Основные")
        self.tabs.addTab(self._paths_tab(), "Сервис и система")
        # The banner is built after the tabs, which is what discovers the locks.
        self.lock_banner = policy.banner(self.locked, self)
        if self.lock_banner is not None:
            layout.addWidget(self.lock_banner)
        layout.addWidget(self.tabs, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _general_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)

        interface = QGroupBox("Интерфейс")
        interface_layout = QVBoxLayout(interface)
        theme_row = QFormLayout()
        theme_row.setContentsMargins(0, 0, 0, 4)
        self.theme_combo = QComboBox()
        self._refill_themes()
        theme_box = QHBoxLayout()
        theme_box.setSpacing(6)
        theme_box.addWidget(self.theme_combo, 1)
        self.theme_button = QPushButton("Темы...")
        self.theme_button.setIcon(icons.icon("themes"))
        self.theme_button.setToolTip(
            "Просмотр всех тем, установка загруженной или поиск новых "
            "on the website"
        )
        self.theme_button.clicked.connect(self._open_themes)
        theme_box.addWidget(self.theme_button, 0)
        theme_row.addRow("Цветовая тема", theme_box)
        interface_layout.addLayout(theme_row)

        self.tree_check = QCheckBox("Показывать дерево папок")
        self.tree_check.setChecked(SETTINGS.get("view/show_tree"))
        # These two are the quick version of what Customize > Toolbar offers.
        self.toolbar_text_check = QCheckBox("Показывать текст кнопок на панели")
        self.toolbar_text_check.setChecked(SETTINGS.get("toolbar/style") != "icon")
        self.large_icons_check = QCheckBox("Крупные кнопки панели")
        self.large_icons_check.setChecked(
            int(SETTINGS.get("toolbar/icon_size")) >= 32
        )
        self.hidden_check = QCheckBox("Показывать скрытые файлы и папки")
        self.hidden_check.setChecked(SETTINGS.get("view/show_hidden"))
        for widget in (
            self.tree_check,
            self.toolbar_text_check,
            self.large_icons_check,
            self.hidden_check,
        ):
            interface_layout.addWidget(widget)

        customize = QPushButton("Настройка панели, списка и макета...")
        customize.setIcon(icons.icon("settings"))
        customize.clicked.connect(self._open_customize)
        interface_layout.addWidget(customize, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(interface)

        compression = QGroupBox("Сжатие")
        compression_form = QFormLayout(compression)
        self.method_combo = QComboBox()
        self.method_combo.addItems(
            ["Store", "Fastest", "Fast", "Normal", "Good", "Best"]
        )
        self.method_combo.setCurrentIndex(int(SETTINGS.get("compression/method")))
        compression_form.addRow("Метод сжатия по умолчанию", self.method_combo)
        layout.addWidget(compression)

        layout.addWidget(self._updates_group())

        self.locked += policy.guard_all({
            "view/theme": self.theme_combo,
            "view/show_tree": self.tree_check,
            "view/show_hidden": self.hidden_check,
            "compression/method": self.method_combo,
            "update/check_on_start": self.update_check,
            "update/automatic": self.update_auto,
            "update/prereleases": self.update_pre,
        })
        # The manager is where a theme is *chosen*, so a locked theme closes
        # it too; installing one that could never be selected is no favour.
        policy.guard(self.theme_button, "view/theme")
        # The two toolbar checkboxes are one setting each, but Customize is the
        # full version of both: disable it only when neither can be changed.
        if policy.guard(self.toolbar_text_check, "toolbar/style"):
            self.locked.append("toolbar/style")
        if policy.guard(self.large_icons_check, "toolbar/icon_size"):
            self.locked.append("toolbar/icon_size")

        layout.addStretch(1)
        return page

    def _updates_group(self) -> QGroupBox:
        """How LinRAR keeps itself current; off until it is asked.

        Checking is a network request the user did not make, so nothing here
        starts switched on, and an administrator can lock the whole ``update/``
        group to settle it for a machine.
        """
        # Imported here, not at the top of the module: linrar.core.updater
        # brings in urllib, and every launch of LinRAR would pay for it whether
        # or not anybody ever opens Settings.  It also has to stay out of the
        # import path that runs before the "this is not Linux" check, because
        # urllib.request itself fails to import on a system that is not the one
        # it was built for.
        from ...core import updater

        box = QGroupBox("Обновления")
        layout = QVBoxLayout(box)
        layout.setSpacing(5)

        self.update_check = QCheckBox("Проверять обновления при запуске LinRAR")
        self.update_check.setChecked(bool(SETTINGS.get("update/check_on_start")))
        self.update_auto = QCheckBox(
            "Скачивать и устанавливать автоматически"
        )
        self.update_auto.setChecked(bool(SETTINGS.get("update/automatic")))
        self.update_pre = QCheckBox("Включая предрелизные версии")
        self.update_pre.setChecked(bool(SETTINGS.get("update/prereleases")))
        # Installing automatically implies looking automatically; saying so by
        # ticking the box is clearer than quietly meaning it.
        self.update_auto.toggled.connect(
            lambda on: on and self.update_check.setChecked(True)
        )
        for widget in (self.update_check, self.update_auto, self.update_pre):
            layout.addWidget(widget)

        state = QLabel(
            f"Эта копия — LinRAR {version_module.describe_state()} "
            f"({version_module.channel()})."
        )
        state.setObjectName("Hint")
        state.setWordWrap(True)
        layout.addWidget(state)

        allowed = updater.eligibility()
        if not allowed:
            note = QLabel(f"{allowed.reason} {allowed.suggestion}")
            note.setObjectName("Hint")
            note.setWordWrap(True)
            layout.addWidget(note)

        check_now = QPushButton("Проверить обновления сейчас...")
        check_now.setIcon(icons.icon("download"))
        check_now.clicked.connect(self._check_updates_now)
        layout.addWidget(check_now, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    def _check_updates_now(self) -> None:
        # Saved first: a check started from here should honour the boxes as
        # they are now, not as they were when the dialog opened.
        self._save_updates()
        SETTINGS.sync()
        from .update import open_updater

        open_updater(self)
        self.update_check.setChecked(bool(SETTINGS.get("update/check_on_start")))

    def _save_updates(self) -> None:
        SETTINGS.set("update/check_on_start", self.update_check.isChecked())
        SETTINGS.set("update/automatic", self.update_auto.isChecked())
        SETTINGS.set("update/prereleases", self.update_pre.isChecked())

    def _paths_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)

        detected = QGroupBox("Инструменты командной строки")
        # A grid rather than a form: the name, the path and the button then
        # line up in real columns, the path box gets every spare pixel, and
        # the margins keep the buttons clear of the group box border.
        grid = QGridLayout(detected)
        grid.setContentsMargins(12, 8, 12, 10)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)

        heading = QLabel("Где LinRAR его нашёл, или путь, который нужно использовать")
        heading.setObjectName("Hint")
        grid.addWidget(heading, 0, 0, 1, 3)

        self.path_edits: dict[str, QLineEdit] = {}
        self.path_labels: dict[str, QLabel] = {}
        for row, (key, label, kind) in enumerate(
            (
                ("rar", "rar", "rar"),
                ("unrar", "unrar", "unrar"),
                ("sevenzip", "7z", "sevenzip"),
                ("zip", "zip", "zip"),
            ),
            start=1,
        ):
            found = tools.find(kind)

            name = QLabel(label)
            name.setMinimumWidth(46)
            if not found:
                name.setObjectName("Warning")   # nothing to run for this one

            edit = QLineEdit(str(SETTINGS.get(f"paths/{key}") or ""))
            edit.setPlaceholderText(found or "не найдено: установите его или укажите путь")
            edit.setMinimumWidth(260)
            edit.setClearButtonEnabled(True)
            edit.setToolTip(
                f"Оставьте пустым, и LinRAR найдёт {label} сам.\n"
                "Заполните это поле, чтобы зафиксировать конкретный бинарный файл."
            )

            browse = QPushButton("Обзор...")
            browse.setFixedWidth(96)
            browse.setAutoDefault(False)
            browse.clicked.connect(
                lambda _c=False, e=edit, n=label: self._browse_tool(e, n)
            )

            grid.addWidget(name, row, 0)
            grid.addWidget(edit, row, 1)
            grid.addWidget(browse, row, 2)
            self.path_edits[key] = edit
            self.path_labels[key] = name
            if policy.guard(edit, f"paths/{key}"):
                # Browsing to a program the setting cannot record is a trap.
                policy.guard(browse, f"paths/{key}")
                self.locked.append(f"paths/{key}")

        note = QLabel(
            "Пусто означает <b>поиск</b>: PATH, затем /usr/local/bin, "
            "/opt/rar, ~/.local/bin, /snap/bin, Flatpak and Nix profiles."
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        note.setToolTip(
            "Принимаются все имена, под которыми распространяются эти инструменты: 7z, 7zz, 7za, "
            "7zr, and unrar, unrar-nonfree, unrar-free."
        )
        # A wrapped label in a grid only gets the height it asks for if the
        # row is allowed to grow to it.
        note.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.MinimumExpanding
        )
        grid.addWidget(note, 5, 0, 1, 3)
        grid.setRowMinimumHeight(5, note.fontMetrics().height() * 2 + 6)

        buttons = QHBoxLayout()
        manage = QPushButton("Управление зависимостями...")
        manage.setIcon(icons.icon("package"))
        manage.setAutoDefault(False)
        manage.clicked.connect(self._open_dependencies)
        rescan = QPushButton("Пересканировать")
        rescan.setIcon(icons.icon("refresh"))
        rescan.setAutoDefault(False)
        rescan.clicked.connect(self._rescan_tools)
        buttons.addWidget(manage)
        buttons.addWidget(rescan)
        buttons.addStretch(1)
        grid.addLayout(buttons, 6, 0, 1, 3)

        layout.addWidget(detected)

        admin = QGroupBox("Права администратора")
        admin_form = QFormLayout(admin)
        self.elevation_combo = QComboBox()
        self.elevation_combo.addItem("Автоматически (рекомендуется)", "auto")
        for method in elevation.METHODS:
            label = method.label + ("" if method.path else "  (не установлено)")
            self.elevation_combo.addItem(label, method.key)
            index = self.elevation_combo.count() - 1
            self.elevation_combo.model().item(index).setEnabled(
                bool(method.path)
            )
        index = self.elevation_combo.findData(SETTINGS.get("admin/method"))
        self.elevation_combo.setCurrentIndex(max(index, 0))
        admin_form.addRow("Запрашивать права через", self.elevation_combo)

        state = QLabel(elevation.SESSION.describe(
            str(SETTINGS.get("admin/method") or "auto")
        ))
        state.setObjectName("Hint")
        state.setWordWrap(True)
        admin_form.addRow(state)
        self.locked += policy.guard_all({"admin/method": self.elevation_combo})
        layout.addWidget(admin)

        stored = QGroupBox("Сохранённые настройки")
        stored_layout = QVBoxLayout(stored)
        where = QLabel(
            f"Всё, что вы измените, записывается в<br><code>{SETTINGS.path}</code>"
        )
        where.setWordWrap(True)
        where.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        stored_layout.addWidget(where)

        # What an administrator has decided for everyone on this machine, said
        # plainly and with the files named, so it can be found and edited.
        system = QLabel(self._system_summary())
        system.setObjectName("Hint")
        system.setWordWrap(True)
        system.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        stored_layout.addWidget(system)

        reset = QPushButton("Сбросить все настройки...")
        reset.setIcon(icons.icon("refresh"))
        reset.clicked.connect(self._reset_all)
        stored_layout.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(stored)

        layout.addStretch(1)
        return page

    def _system_summary(self) -> str:
        """The system-wide layer as rich text for the "Сохранённые настройки" box."""
        system = SETTINGS.system
        if not system.files and not system.problems:
            return (
                "Общесистемная конфигурация не установлена. Администратор "
                f"can create <code>{settings_module.SYSTEM_CONFIG_DIR}/"
                f"{settings_module.CONFIG_NAME}</code> to set defaults for "
                "every user of this machine."
            )
        lines = ["Общесистемные настройки, применяемые перед вашими, берутся из:"]
        for path in system.files:
            count = list(system.origin.values()).count(path)
            lines.append(
                f"<code>{path}</code>: {count} setting{'' if count == 1 else 's'}"
            )
        for problem in system.problems:
            lines.append(f"<b>could not be read:</b> {problem}")
        locked = system.locked_keys()
        if locked:
            lines.append(
                f"{len(locked)} of them {'is' if len(locked) == 1 else 'are'} "
                "locked: shown greyed out here and left alone when you save."
            )
        return "<br>".join(lines)

    def _browse_tool(self, edit: QLineEdit, name: str) -> None:
        start = edit.text().strip() or edit.placeholderText() or "/usr/bin"
        if not os.path.exists(start):
            start = "/usr/bin"
        path, _filter = QFileDialog.getOpenFileName(
            self, f"Выберите программу {name}", start
        )
        if path:
            edit.setText(path)

    def _rescan_tools(self) -> None:
        """Look for the tools again, after installing one outside LinRAR."""
        for key, edit in self.path_edits.items():
            SETTINGS.set(f"paths/{key}", edit.text().strip())
        SETTINGS.sync()
        REGISTRY.refresh()
        for key, kind in (("rar", "rar"), ("unrar", "unrar"),
                          ("sevenzip", "sevenzip"), ("zip", "zip")):
            found = tools.find(kind, str(SETTINGS.get(f"paths/{key}") or ""))
            edit = self.path_edits[key]
            edit.setPlaceholderText(found or "не найдено: установите его или укажите путь")
            name = self.path_labels[key]
            name.setObjectName("" if found else "Warning")
            name.style().unpolish(name)
            name.style().polish(name)

    def _reset_all(self) -> None:
        extra = (
            "\n\nНастройки, которые ваш администратор применяет ко всем пользователям этой "
            "machine stay in force; they are not yours to clear."
            if SETTINGS.system.active else ""
        )
        reply = QMessageBox.question(
            self,
            "Сбросить все настройки",
            "Забыть все сохранённые настройки: тему, панель инструментов, разметку, "
            "compression and extraction defaults, favourites and history?\n\n"
            "Также удаляются сохранённые пароли и профили сжатия. Ваши архивы "
            "are untouched." + extra,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        SETTINGS.reset_all()
        QMessageBox.information(
            self,
            "Сбросить все настройки",
            "Настройки сброшены. Перезапустите LinRAR, чтобы начать с значений по умолчанию.",
        )
        self.reject()

    def _open_dependencies(self) -> None:
        from .dependencies import DependenciesDialog

        DependenciesDialog(self).exec()

    def _open_customize(self) -> None:
        from .customize import CustomizeDialog

        window = self.parent()
        dialog = CustomizeDialog(window)
        if window is not None and hasattr(window, "_apply_customization"):
            dialog.applied.connect(window._apply_customization)
            if dialog.exec() == CustomizeDialog.DialogCode.Accepted:
                window._apply_customization()
        else:
            dialog.exec()
        # The toolbar controls here may now disagree with what Customize did.
        self.toolbar_text_check.setChecked(SETTINGS.get("toolbar/style") != "icon")
        self.large_icons_check.setChecked(
            int(SETTINGS.get("toolbar/icon_size")) >= 32
        )

    def _refill_themes(self) -> None:
        """Fill the theme combo from what is installed.

        Called again after the Theme Manager closes, which may have added or
        deleted one.  A pack's row is drawn from the pack's own icon build, so
        the list shows what each theme looks like rather than a dozen copies of
        the one already in force.
        """
        wanted = theme.active()
        self.theme_combo.blockSignals(True)
        self.theme_combo.clear()
        for name in theme.available():
            variant = theme.variant_of(theme.colors_for(name))
            self.theme_combo.addItem(
                icons.icon_for(name, f"theme-{variant}"), theme.label(name), name
            )
        # The live theme wins: it is what the user is looking at right now.
        self.theme_combo.setCurrentIndex(
            max(self.theme_combo.findData(wanted), 0)
        )
        self.theme_combo.blockSignals(False)

    def _open_themes(self) -> None:
        """The full chooser, with its previews, from the one line here."""
        from .themes import ThemeManagerDialog

        window = self.parent()
        ThemeManagerDialog(window if window is not None else self).exec()
        if window is not None and hasattr(window, "_sync_theme_widgets"):
            window._sync_theme_widgets()
        self._refill_themes()

    def _save(self) -> None:
        SETTINGS.set("view/theme", self.theme_combo.currentData())
        SETTINGS.set("view/show_tree", self.tree_check.isChecked())
        style = SETTINGS.get("toolbar/style")
        if self.toolbar_text_check.isChecked():
            SETTINGS.set("toolbar/style", "under" if style == "icon" else style)
        else:
            SETTINGS.set("toolbar/style", "icon")
        SETTINGS.set(
            "toolbar/icon_size", 32 if self.large_icons_check.isChecked() else 24
        )
        SETTINGS.set("view/show_hidden", self.hidden_check.isChecked())
        SETTINGS.set("compression/method", self.method_combo.currentIndex())
        self._save_updates()
        SETTINGS.set("admin/method", self.elevation_combo.currentData())
        for key, edit in self.path_edits.items():
            SETTINGS.set(f"paths/{key}", edit.text().strip())
        REGISTRY.refresh()
        SETTINGS.sync()
        self.accept()


class AboutDialog(QDialog):
    """Help > About LinRAR."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle("О программе LinRAR")
        self.setWindowIcon(icons.icon("app"))
        self.setFixedWidth(500)

        colors = theme.current()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(14)
        icon_label = QLabel()
        icon_label.setPixmap(icons.pixmap("app", 64))
        icon_label.setFixedSize(70, 70)
        header.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)

        text = QLabel(
            "<div style='font-size:15pt; font-weight:bold'>LinRAR "
            "<span style='font-weight:normal'>for Linux</span></div>"
            f"<div style='color:{colors.text_dim}; margin-top:2px'>"
            f"Version {version_module.describe_state()} &nbsp;-&nbsp; PyQt6</div>"
            "<div style='margin-top:9px'>A native Linux archive manager with "
            "the classic WinRAR interface, built on top of the <b>rar</b>, "
            "<b>unrar</b> and <b>7z</b> command line tools.</div>"
        )
        text.setWordWrap(True)
        header.addWidget(text, 1)
        layout.addLayout(header)

        layout.addWidget(_rule())

        links_box = QGroupBox("Проект")
        links_layout = QVBoxLayout(links_box)
        links_layout.setSpacing(5)
        for caption, url in (
            ("Веб-сайт", WEBSITE),
            ("Исходный код", REPOSITORY),
            ("Форк", FORK),
            (f"Создано {AUTHOR}", PORTFOLIO),
        ):
            links_layout.addWidget(_link_row(caption, url, colors))
        layout.addWidget(links_box)

        note = QLabel(
            "LinRAR распространяется по лицензии MIT. RAR и UnRAR — авторское право (c) Alexander "
            "Roshal; это независимый интерфейс и не аффилирован "
            "с win.rar GmbH."
        )
        note.setObjectName("Hint")
        note.setWordWrap(True)
        layout.addWidget(note)

        row = QHBoxLayout()
        visit = QPushButton("Веб-сайт")
        visit.setIcon(icons.icon("globe"))
        visit.setToolTip(WEBSITE)
        visit.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(WEBSITE)))
        row.addWidget(visit)
        source = QPushButton("GitHub")
        source.setIcon(icons.icon("globe"))
        source.setToolTip(REPOSITORY)
        source.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(REPOSITORY))
        )
        row.addWidget(source)
        row.addStretch(1)
        ok = QPushButton("ОК")
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        layout.addLayout(row)


class HelpDialog(QDialog):
    """Help > Help topics: the short manual, in place of a message box."""

    OVERVIEW, SHORTCUTS, FORMATS = 0, 1, 2

    def __init__(self, parent, page: int = OVERVIEW) -> None:
        super().__init__(parent)
        self.setWindowTitle("Справка LinRAR")
        self.setWindowIcon(icons.icon("help"))
        self.resize(600, 500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        header = QHBoxLayout()
        header.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(icons.pixmap("help", 32))
        header.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel("Использование LinRAR")
        title.setObjectName("Heading")
        header.addWidget(title, 1)
        layout.addLayout(header)

        self.tabs = QTabWidget()
        for label, html in (
            ("Начало работы", _help_overview()),
            ("Горячие клавиши", _help_shortcuts()),
            ("Форматы и инструменты", _help_formats()),
        ):
            self.tabs.addTab(_page(html), label)
        self.tabs.setCurrentIndex(page)
        layout.addWidget(self.tabs, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class BenchmarkDialog(QDialog):
    """Tools > Benchmark, a light stand-in for WinRAR's speed test."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setWindowTitle("Тестирование и тест оборудования")
        self.setWindowIcon(icons.icon("test"))
        self.resize(400, 220)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        self.status = QLabel("Нажмите «Начать», чтобы измерить скорость сжатия.")
        layout.addWidget(self.status)

        self.bar = QProgressBar()
        layout.addWidget(self.bar)

        form = QFormLayout()
        self.speed_label = QLabel("-")
        form.addRow("Скорость сжатия", self.speed_label)
        layout.addLayout(form)

        layout.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.start_button = QPushButton("Начать")
        self.start_button.clicked.connect(self._start)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        row.addWidget(self.start_button)
        row.addWidget(close)
        layout.addLayout(row)

        self._task = None

    def closeEvent(self, event) -> None:
        if self._task is not None and self._task.isRunning():
            self._task.cancel()
            self._task.wait(3000)
        super().closeEvent(event)

    def _start(self) -> None:
        """Run the benchmark on a worker thread so the UI stays responsive."""
        import os as _os
        import shutil
        import tempfile
        import time

        from ...core.models import CompressOptions, CompressionMethod
        from ...core.tasks import Task

        if not REGISTRY.rar.rar:
            self.status.setText(
                "Для тестирования требуется команда 'rar', но она не "
                "found. Install it via Tools > Dependencies."
            )
            return

        self.start_button.setEnabled(False)
        self.status.setText("Выполняется...")
        self.bar.setRange(0, 0)

        workdir = tempfile.mkdtemp(prefix="linrar-bench-")

        def work(_ctx):
            sample = _os.path.join(workdir, "sample.dat")
            # Semi-compressible data gives a more representative number than
            # either pure random bytes or a long run of zeroes.
            block = (b"LinRAR benchmark sample data block. " * 64) + _os.urandom(1024)
            with open(sample, "wb") as handle:
                for _ in range(400):
                    handle.write(block)
            size = _os.path.getsize(sample)
            options = CompressOptions(
                archive_path=_os.path.join(workdir, "bench.rar"),
                method=CompressionMethod.NORMAL,
                base_folder=workdir,
                recurse_subfolders=False,
            )
            started = time.monotonic()
            REGISTRY.rar.create([sample], options)
            elapsed = max(time.monotonic() - started, 0.001)
            return size / elapsed

        def finish(message: str, speed: float = 0.0) -> None:
            self.bar.setRange(0, 100)
            self.bar.setValue(100)
            self.start_button.setEnabled(True)
            self.status.setText(message)
            if speed:
                self.speed_label.setText(f"{format_size_short(speed)}/s")
            shutil.rmtree(workdir, ignore_errors=True)
            self._task = None

        task = Task(work, "Benchmark", self)
        task.succeeded.connect(lambda speed: finish("Готово.", speed))
        task.failed.connect(lambda exc: finish(f"Тест не удался: {exc}"))
        self._task = task
        task.start()


def _rule() -> QWidget:
    """A hairline separator that follows the theme."""
    line = QWidget()
    line.setObjectName("Rule")
    line.setFixedHeight(1)
    return line


def _page(body: str) -> QTextBrowser:
    view = QTextBrowser()
    view.setOpenExternalLinks(True)
    colors = theme.current()
    view.setHtml(
        f'<body style="color:{colors.text}; font-size:9pt; '
        f'line-height:140%">{body}</body>'
    )
    return view


def _section(title: str) -> str:
    colors = theme.current()
    return (
        f'<div style="color:{colors.group_title}; font-size:10pt; '
        f'font-weight:bold; margin:12px 0 4px 0">{title}</div>'
    )


def _rows(pairs: list[tuple[str, str]]) -> str:
    colors = theme.current()
    cells = "".join(
        f'<tr><td style="padding:3px 16px 3px 0; white-space:nowrap">'
        f'<b>{key}</b></td>'
        f'<td style="padding:3px 0; color:{colors.text}">{value}</td></tr>'
        for key, value in pairs
    )
    return f'<table cellspacing="0" cellpadding="0">{cells}</table>'


def _help_overview() -> str:
    return (
        _section("Просмотр")
        + "<p>LinRAR начинается как файловый менеджер. Дважды щёлкните по архиву, "
        "чтобы войти в него, и окно превратится в обозреватель архивов; строка "
        "<b>..</b> наверху вернёт обратно. Дерево папок слева следует за тем, "
        "что из двух вы смотрите.</p>"
        + "<p><b>Alt+Left</b> и <b>Alt+Right</b> — Назад и Вперёд, "
        "<b>Backspace</b> — на уровень выше, <b>Ctrl+L</b> позволяет ввести "
        "путь, а <b>F5</b> перечитывает папку и сбрасывает фильтр поиска. "
        "<b>Файл &gt; Недавние</b> хранит архивы, которые вы открывали недавно, "
        "а файлы можно перетаскивать прямо из списка, в том числе из открытого "
        "архива — они распаковываются на лету.</p>"
        + _section("Поиск")
        + "<p><b>Ctrl+F</b> запрашивает маску имени и, если хотите, текст. "
        "Маска сама по себе фильтрует список на месте. Добавьте текст — и "
        "LinRAR прочитает сами файлы, внутри открытого архива или через "
        "текущую папку и всё её содержимое, и покажет каждую строку, "
        "содержащую его.</p>"
        + "<p><b>Ctrl+K</b> вычисляет CRC32, MD5, SHA-1, SHA-256 и SHA-512 "
        "для всего выделенного, на диске или внутри архива, за один проход "
        "по байтам. Вставьте опубликованную контрольную сумму в поле внизу — "
        "и программа скажет, какой файл ей соответствует.</p>"
        + _section("Когда файл не открывается")
        + "<p>Архивы распознаются по содержимому, а не по именам, поэтому файл "
        "открывается как бы его ни называли. Когда открыть его нельзя, "
        "LinRAR показывает, что он действительно нашёл: чем файл является, "
        "что заявляло его имя, какой инструмент нужен и установлен ли он, "
        "и первые байты файла — вместе с тем, что можно сделать. "
        "Тот же отчёт доступен из терминала командой <b>linrar -i FILE</b>.</p>"
        + _section("Создание архива")
        + "<p>Выберите файлы, нажмите <b>Добавить</b> (Alt+A) — и откроется диалог "
        "<i>Имя архива и параметры</i>. Выберите формат и метод сжатия, при "
        "желании разделите результат на тома, задайте пароль или сохраните "
        "весь набор настроек как профиль для следующего раза.</p>"
        + "<p>Отметьте там <b>Создать SFX-архив</b>, чтобы получить "
        "самораспаковывающийся архив за тот же шаг, и выберите тип рядом: "
        "<b>AppImage</b>, который распаковывает себя на любом Linux без "
        "установленных пакетов, или небольшой <b>.sfx stub</b> от rar. "
        "<b>Параметры...</b> открывает полный модуль SFX. Уже существующий "
        "архив конвертируется так же через <b>Команды &gt; Конвертировать "
        "архив в SFX</b> (Alt+S).</p>"
        + _section("Извлечение")
        + "<p><b>Извлечь файлы...</b> (Alt+E) спрашивает, куда должны попасть "
        "файлы и как обращаться с существующими. <b>Alt+W</b> распаковывает "
        "прямо в текущую папку. <b>Тест</b> (Alt+T) проверяет архив, "
        "ничего не записывая.</p>"
        + _section("Защита и восстановление")
        + "<p>Запись восстановления (Alt+P) позволяет позже исправить повреждённый "
        "RAR-архив, тома восстановления восстанавливают отсутствующую часть "
        "набора томов, а <b>Восстановить</b> (Alt+R) задействует и то и другое. "
        "<b>Alt+S</b> превращает архив в самораспаковывающийся AppImage.</p>"
        + _section("Внешний вид")
        + "<p>Одна кнопка меняет облик LinRAR: <b>палитра</b> в углу строки меню, "
        "<b>Параметры &gt; Темы</b> или <b>Ctrl+Shift+M</b>. Панель "
        "инструментов, дерево папок, панель комментария и столбцы списка "
        "файлов включаются и выключаются в <b>Параметры &gt; Макет</b> и "
        "<b>Параметры &gt; Список файлов</b>.</p>"
        + "<p>Менеджер тем показывает светлые и тёмные темы, встроенные в LinRAR, "
        "и все установленные вами, и демонстрирует каждую как работающую "
        "уменьшенную копию этого окна прежде, чем применить её: тема меняет "
        "все тридцать девять значков так же тщательно, как и оформление. "
        "Ещё десять — на <b>linrar.vercel.app/themes</b>, а "
        "<b>linrar.vercel.app/create</b> собирает тему из дюжины цветов.</p>"
        + "<p><b>Перетащите тему на это окно, чтобы установить её</b>: папку или "
        "файл <b>.linrar-theme</b>, сколько угодно сразу. Окно показывает "
        "папку, где они хранятся, и сброс прямо туда тоже работает. "
        "Тема, которая не загружается, показывается в разделе <i>требует "
        "исправления</i> с описанием проблемы и подсказкой, что написать "
        "вместо — а не тихо исчезает.</p>"
    )


def _help_shortcuts() -> str:
    return (
        _section("Команды")
        + _rows(
            [
                ("Alt+A", "Добавить выбранные файлы в архив"),
                ("Alt+E", "Извлечь в выбранную папку"),
                ("Alt+W", "Извлечь в текущую папку"),
                ("Alt+T", "Тест архива"),
                ("Alt+V", "Просмотреть выбранный файл"),
                ("Alt+I", "Информация об архиве"),
                ("Alt+R", "Восстановить архив"),
                ("Alt+P", "Добавить запись восстановления"),
                ("Alt+S", "Конвертировать архив в самораспаковывающийся"),
                ("Alt+Q", "Конвертировать архивы в другой формат"),
                ("Alt+G", "Сформировать отчёт о содержимом"),
                ("Ctrl+K", "Вычислить контрольные суммы для выбранных файлов"),
                ("Del", "Удалить выделенное"),
                ("F2", "Переименовать"),
                ("F7", "Новая папка"),
            ]
        )
        + _section("Просмотр и выделение")
        + _rows(
            [
                ("Ctrl+O", "Открыть архив"),
                ("Ctrl+W", "Закрыть архив"),
                ("Alt+Left / Alt+Right", "Назад и вперёд"),
                ("Backspace", "На уровень выше"),
                ("Ctrl+L", "Введите путь на панели адреса"),
                ("Ctrl+G", "Перейти к папке"),
                ("F5", "Обновить и сбросить фильтр"),
                ("Ctrl+F", "Найти файлы"),
                ("Ctrl+A", "Выделить всё"),
                ("+ / - / *", "Выделение, снятие и инверсия по маске файлов"),
                ("Ctrl+C / X / V", "Копирование, вырезка и вставка"),
                ("Ctrl+Shift+C", "Копировать путь в буфер обмена"),
                ("Alt+Enter", "Свойства"),
            ]
        )
        + _section("Приложение")
        + _rows(
            [
                ("Ctrl+T", "Показать или скрыть дерево папок"),
                ("Ctrl+H", "Показать или скрыть скрытые файлы"),
                ("Ctrl+Shift+M", "Темы: выберите или установите"),
                ("Ctrl+P", "Задать пароль по умолчанию"),
                ("Ctrl+S", "Настройки"),
                ("Ctrl+D", "Добавить в избранное"),
                ("F1", "Эта справка"),
                ("Ctrl+Q", "Выход"),
            ]
        )
    )


def _help_formats() -> str:
    colors = theme.current()
    return (
        _section("Форматы")
        + _rows(
            [
                (
                    "RAR",
                    "Лучшее сжатие, плюс solid-архивы, записи "
                    "восстановления, шифрование имён и тома. Требуется "
                    "<b>rar</b> для создания, <b>unrar</b> для чтения.",
                ),
                ("RAR4", "Старый формат RAR для максимальной совместимости."),
                ("ZIP", "Самый переносимый формат; читается везде."),
                ("7Z", "Сильное сжатие, обрабатывается <b>7z</b>."),
                (
                    "Прочие",
                    "Архивы TAR, GZ, BZ2, XZ, ISO и CAB можно просматривать и распаковывать "
                    "при установленном 7-Zip.",
                ),
            ]
        )
        + _section("Инструменты командной строки")
        + _rows(
            [
                ("unrar", "Читает, извлекает и проверяет RAR-архивы. "
                          "Нужен вообще для открытия .rar файлов."),
                ("rar", "Создаёт и изменяет RAR-архивы: сжатие, "
                        "записи восстановления, защита, SFX. Shareware от "
                        "RARLAB."),
                ("7z", "Поддержка 7z, TAR, GZip, BZip2, XZ, ISO и CAB."),
                ("zip", "Создание ZIP с паролем. Обычное чтение и запись "
                        "ZIP не требуют установки чего-либо."),
                ("squashfs-tools", "Сборка самораспаковывающихся AppImage."),
                ("secret-tool", "Хранение сохранённых паролей в системной "
                                "ключевой цепи вместо собственного файла LinRAR."),
            ]
        )
        + _section("Найдено в этой системе")
        + f'<pre style="color:{colors.text_dim}">{REGISTRY.describe_tools()}</pre>'
        + "<p>Всё недостающее можно установить кнопкой <b>Зависимости</b> на "
        "панели инструментов, которая управляет менеджером пакетов вашего "
        "дистрибутива. <b>Настройки &gt; Сервис и система</b> может указать "
        "LinRAR на конкретный бинарный файл, если у вас их несколько.</p>"
    )


def _link_row(caption: str, url: str, colors) -> QWidget:
    """A captioned, clickable link for the About window.

    The scheme is dropped from what is shown (it is noise in a link nobody
    has to type) while the anchor keeps the real address.
    """
    row = QWidget()
    box = QHBoxLayout(row)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(9)
    badge = QLabel()
    badge.setPixmap(icons.pixmap("globe", 16))
    badge.setFixedWidth(20)
    box.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

    shown = url.split("://", 1)[-1].rstrip("/")
    label = QLabel(
        f"<span style='color:{colors.text_dim}'>{caption}</span>"
    )
    label.setMinimumWidth(104)
    box.addWidget(label, 0)
    link = QLabel(
        f"<a href='{url}' style='color:{colors.link}; text-decoration:none'>"
        f"{shown}</a>"
    )
    link.setOpenExternalLinks(True)
    link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    link.setToolTip(url)
    box.addWidget(link, 1)
    return row


def _wrapped(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


