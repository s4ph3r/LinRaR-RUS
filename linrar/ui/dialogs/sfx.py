"""The "Самораспаковывающийся архив" dialogs.

Linux has two sensible answers to WinRAR's self-extracting ``.exe``: an
**AppImage**, the single double-clickable executable, and rar's own tiny
``.sfx`` shell stub.  They are not two settings of one thing -- one is a
configurable AppImage with a licence page and an icon, the other is a script
that takes no options at all -- so they get two dialogs rather than one with
half of it greyed out:

:class:`SfxKindDialog`
    Which of the two, with the difference explained.  Only *Commands > Convert
    archive to SFX* needs it; the Add dialog already has the choice on its own
    form.
:class:`SfxDialog`
    The AppImage's options, and nothing else.  Every page in it describes an
    AppImage, which is why the format is no longer one of the things it asks.
"""

from __future__ import annotations

import os
from typing import Optional

from PyQt6.QtCore import QBuffer, QIODevice, Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...core.sfx import (
    APPIMAGE,
    RAR_STUB,
    SfxOptions,
    appimage_ready,
    runtime_arch,
)
from .. import icons


class SfxKindDialog(QDialog):
    """Which kind of self-extracting archive, with the difference explained.

    Two paragraphs and two buttons.  It exists because the two formats are not
    variations of each other: picking one decides whether there is anything
    further to configure at all.
    """

    def __init__(self, parent=None, archive_path: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Конвертировать в самораспаковывающийся архив")
        self.setWindowIcon(icons.icon("sfx"))
        self.setModal(True)
        self.setMinimumWidth(500)
        #: Set to APPIMAGE or RAR_STUB when the user chooses one.
        self.chosen = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(icons.pixmap("sfx", 40))
        icon.setFixedSize(44, 44)
        header.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        title = QLabel(
            f"<b>Сделать {os.path.basename(archive_path) or 'этот архив'} "
            "самораспаковывающимся</b><br>"
            "Выберите, чем должен быть готовый файл."
        )
        title.setWordWrap(True)
        header.addWidget(title, 1)
        root.addLayout(header)

        ready, note = appimage_ready()
        appimage_button = QPushButton("  AppImage")
        appimage_button.setIcon(icons.icon("sfx"))
        appimage_button.setDefault(True)
        appimage_button.clicked.connect(lambda: self._choose(APPIMAGE))
        appimage_text = QLabel(
            "Один исполняемый файл, который распаковывает себя при запуске: "
            "Linux-аналог самораспаковывающегося <code>.exe</code> из WinRAR. "
            "Настраивается: папка назначения, лицензия, значок и что запускается "
            "после.<br>"
            f"<span style='color:{'' if ready else '#B00020'}'>"
            f"Архитектура: {runtime_arch()} - {note}</span>"
        )
        appimage_text.setWordWrap(True)
        appimage_text.setObjectName("Hint")

        stub_button = QPushButton("  RAR .sfx stub")
        stub_button.setIcon(icons.icon("archive-small"))
        stub_button.clicked.connect(lambda: self._choose(RAR_STUB))
        stub_text = QLabel(
            "небольшой самораспаковывающийся скрипт-оболочка от rar. Работает на любой "
            "Linux-машине с оболочкой, не требует ничего дополнительного для "
            "сборки и не принимает параметров."
        )
        stub_text.setWordWrap(True)
        stub_text.setObjectName("Hint")

        for button, text in ((appimage_button, appimage_text),
                             (stub_button, stub_text)):
            # A frame rather than a group box: an untitled group box still
            # reserves the room its title would have taken, which reads as a
            # gap nobody put there.
            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            box = QVBoxLayout(card)
            box.setContentsMargins(10, 10, 10, 10)
            box.setSpacing(5)
            button.setMinimumHeight(30)
            box.addWidget(button)
            box.addWidget(text)
            root.addWidget(card)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        root.addLayout(buttons)

    def _choose(self, kind: str) -> None:
        self.chosen = kind
        self.accept()


class SfxDialog(QDialog):
    """The AppImage SFX module's options.

    Mirrors WinRAR's SFX module configuration, with the Windows-only pages
    (registry keys, shortcuts) replaced by their Linux equivalents.  Every page
    here describes an AppImage; the ``.sfx`` stub takes no configuration, so it
    never reaches this window -- :class:`SfxKindDialog` sends it straight to
    the converter instead.
    """

    def __init__(
        self,
        parent=None,
        archive_path: str = "",
        sfx_format: str = APPIMAGE,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Самораспаковывающийся архив (AppImage)")
        self.setWindowIcon(icons.icon("sfx"))
        self.setModal(True)
        self.resize(580, 540)

        self.archive_path = archive_path
        self._icon_png: Optional[bytes] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        root.addWidget(self._build_header())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general(), "Основные")
        self.tabs.addTab(self._build_setup(), "Установка")
        self.tabs.addTab(self._build_modes(), "Режимы")
        self.tabs.addTab(self._build_text(), "Текст и значок")
        self.tabs.addTab(self._build_license(), "Лицензия")
        self.tabs.addTab(self._build_advanced(), "Расширенные")
        root.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton("ОК")
        ok.setDefault(True)
        ok.clicked.connect(self._accept)
        cancel = QPushButton("Отмена")
        cancel.clicked.connect(self.reject)
        help_button = QPushButton("Справка")
        help_button.clicked.connect(self._show_help)
        for button in (ok, cancel, help_button):
            buttons.addWidget(button)
        root.addLayout(buttons)

    # -- header ------------------------------------------------------------

    def _build_header(self) -> QGroupBox:
        """What is being built, and whether this machine can build it.

        No format to choose any more -- but the readiness line stays, because
        "AppImages cannot be built on this architecture" is worth knowing
        before filling in six pages of options rather than after.
        """
        group = QGroupBox("AppImage")
        box = QVBoxLayout(group)
        box.setSpacing(3)

        summary = QLabel(
            "Один исполняемый файл, который распаковывает себя при запуске: "
            "Linux-аналог самораспаковывающегося <code>.exe</code> из WinRAR."
        )
        summary.setWordWrap(True)
        box.addWidget(summary)

        ready, note = appimage_ready()
        # Qt only treats a label as rich text when it contains a tag, so plain
        # entities like &nbsp; would show up literally.
        self.state_label = QLabel(
            f"<span>Архитектура: {runtime_arch()} &nbsp;-&nbsp; </span>"
            + (
                note
                if ready
                else f"<span style='color:#B00020'>{note}</span>"
            )
        )
        self.state_label.setWordWrap(True)
        self.state_label.setObjectName("Hint")
        box.addWidget(self.state_label)
        return group

    @property
    def sfx_format(self) -> str:
        """Always the AppImage: this window configures nothing else.

        Kept so the callers that record what was built keep reading the same
        attribute they always did.
        """
        return APPIMAGE

    # -- tabs --------------------------------------------------------------

    def _build_general(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        group = QGroupBox("Путь распаковки")
        form = QFormLayout(group)
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("~/MyApplication  (пусто = текущая папка)")
        form.addRow("Папка назначения по умолчанию", self.path_edit)
        note = QLabel(
            "Начальный ~ раскрывается на целевой машине. Оставьте пустым, чтобы "
            "распаковать в тот каталог, откуда запущен архив."
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        form.addRow(note)
        layout.addWidget(group)

        self.ask_check = QCheckBox("Спрашивать пользователя о папке назначения")
        self.ask_check.setChecked(True)
        layout.addWidget(self.ask_check)

        layout.addStretch(1)
        return page

    def _build_setup(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        group = QGroupBox("Запустить после распаковки")
        form = QFormLayout(group)
        self.run_after_edit = QLineEdit()
        self.run_after_edit.setPlaceholderText("./install.sh")
        form.addRow("Команда", self.run_after_edit)
        layout.addWidget(group)

        before_group = QGroupBox("Запустить перед распаковкой")
        before_form = QFormLayout(before_group)
        self.run_before_edit = QLineEdit()
        before_form.addRow("Команда", self.run_before_edit)
        layout.addWidget(before_group)

        note = QLabel(
            "Команды выполняются с папкой назначения в качестве рабочей "
            "используя /bin/sh."
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        layout.addWidget(note)

        layout.addStretch(1)
        return page

    def _build_modes(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        silent_group = QGroupBox("Тихий режим")
        silent_layout = QVBoxLayout(silent_group)
        self.silent_group = QButtonGroup(self)
        self.mode_all = QRadioButton("Показывать все диалоги")
        self.mode_silent = QRadioButton("Скрыть все диалоги (полностью без участия)")
        self.mode_all.setChecked(True)
        for button in (self.mode_all, self.mode_silent):
            self.silent_group.addButton(button)
            silent_layout.addWidget(button)
        layout.addWidget(silent_group)

        overwrite_group = QGroupBox("Режим перезаписи")
        overwrite_layout = QVBoxLayout(overwrite_group)
        self.overwrite_group = QButtonGroup(self)
        self.ow_overwrite = QRadioButton("Перезаписывать все файлы")
        self.ow_skip = QRadioButton("Пропуск существующих файлов")
        self.ow_rename = QRadioButton("Переименовывать распакованные файлы")
        self.ow_overwrite.setChecked(True)
        for button in (self.ow_overwrite, self.ow_skip, self.ow_rename):
            self.overwrite_group.addButton(button)
            overwrite_layout.addWidget(button)
        layout.addWidget(overwrite_group)

        layout.addStretch(1)
        return page

    def _build_text(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        form = QFormLayout()
        self.title_edit = QLineEdit(
            os.path.splitext(os.path.basename(self.archive_path))[0] or
            "Самораспаковывающийся архив"
        )
        form.addRow("Заголовок окна SFX", self.title_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("Отображаемый текст"))
        self.description_edit = QPlainTextEdit()
        self.description_edit.setPlaceholderText(
            "Показывается пользователю перед началом распаковки."
        )
        self.description_edit.setMaximumHeight(110)
        layout.addWidget(self.description_edit)

        icon_group = QGroupBox("Значок")
        icon_row = QHBoxLayout(icon_group)
        self.icon_preview = QLabel()
        self.icon_preview.setPixmap(icons.pixmap("archive", 48))
        self.icon_preview.setFixedSize(56, 56)
        self.icon_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_row.addWidget(self.icon_preview)
        choose = QPushButton("Загрузить значок...")
        choose.clicked.connect(self._choose_icon)
        reset = QPushButton("Использовать по умолчанию")
        reset.clicked.connect(self._reset_icon)
        icon_row.addWidget(choose)
        icon_row.addWidget(reset)
        icon_row.addStretch(1)
        layout.addWidget(icon_group)

        layout.addStretch(1)
        return page

    def _build_license(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        form = QFormLayout()
        self.license_title_edit = QLineEdit()
        self.license_title_edit.setPlaceholderText("Лицензионное соглашение")
        form.addRow("Заголовок окна лицензии", self.license_title_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("Текст лицензии"))
        self.license_edit = QPlainTextEdit()
        self.license_edit.setPlaceholderText(
            "Если заполнено, пользователь должен принять его перед распаковкой."
        )
        layout.addWidget(self.license_edit, 1)
        return page

    def _build_advanced(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        group = QGroupBox("Запись рабочего стола")
        form = QFormLayout(group)
        self.desktop_check = QCheckBox(
            "Создать запись в меню рабочего стола после распаковки"
        )
        form.addRow(self.desktop_check)
        self.desktop_name_edit = QLineEdit()
        self.desktop_name_edit.setPlaceholderText("Моё приложение")
        form.addRow("Имя записи", self.desktop_name_edit)
        self.desktop_exec_edit = QLineEdit()
        self.desktop_exec_edit.setPlaceholderText("bin/myapp")
        form.addRow("Команда (относительно назначения)", self.desktop_exec_edit)
        layout.addWidget(group)

        note = QLabel(
            "Это Linux-аналог ярлыка и записей реестра WinRAR "
            "записей: она пишет .desktop-файл в "
            "~/.local/share/applications на целевой машине."
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        layout.addWidget(note)

        layout.addStretch(1)
        return page

    # -- behaviour ---------------------------------------------------------

    def _choose_icon(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, "Выберите значок", "", "Изображения (*.png *.jpg *.jpeg *.svg *.xpm)"
        )
        if not path:
            return
        from PyQt6.QtGui import QPixmap

        pixmap = QPixmap(path)
        if pixmap.isNull():
            QMessageBox.warning(self, "LinRAR", "Не удалось загрузить это изображение.")
            return
        scaled = pixmap.scaled(
            256, 256,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self._icon_png = _pixmap_to_png(scaled)
        self.icon_preview.setPixmap(
            scaled.scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
        )

    def _reset_icon(self) -> None:
        self._icon_png = None
        self.icon_preview.setPixmap(icons.pixmap("archive", 48))

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            "Справка",
            "Самораспаковывающийся AppImage\n\n"
            "Один исполняемый файл, который распаковывает себя при запуске, без необходимости "
            "установки. Извлекатель unrar встроен внутрь, поэтому работает даже "
            "на машине без инструментов RAR. Это Linux-аналог "
            "самораспаковывающегося .exe из WinRAR, и каждая страница этого окна "
            "его описывает.\n\n"
            "    ./Archive.AppImage --help\n"
            "    ./Archive.AppImage -d ~/somewhere --silent\n"
            "    ./Archive.AppImage --list\n\n"
            "Другой вид — собственная .sfx-заглушка rar, она меньше и требует "
            "дополнительных инструментов для сборки, но она вообще не принимает параметров -- "
            "поэтому у неё нет своего окна.",
        )

    def _accept(self) -> None:
        if self.desktop_check.isChecked() and not self.desktop_exec_edit.text().strip():
            QMessageBox.warning(
                self,
                "LinRAR",
                "Введите команду для запуска, или отключите запись рабочего стола "
                "в параметре.",
            )
            self.tabs.setCurrentIndex(5)
            return
        self.accept()

    # -- result ------------------------------------------------------------

    def options(self) -> SfxOptions:
        if self._icon_png is not None:
            icon_png = self._icon_png
        else:
            icon_png = _pixmap_to_png(icons.pixmap("archive", 256))

        overwrite = "overwrite"
        if self.ow_skip.isChecked():
            overwrite = "skip"
        elif self.ow_rename.isChecked():
            overwrite = "rename"

        return SfxOptions(
            default_path=self.path_edit.text().strip(),
            ask_destination=self.ask_check.isChecked(),
            run_after=self.run_after_edit.text().strip(),
            run_before=self.run_before_edit.text().strip(),
            silent=self.mode_silent.isChecked(),
            overwrite=overwrite,
            title=self.title_edit.text().strip() or "Самораспаковывающийся архив",
            description=self.description_edit.toPlainText().strip(),
            icon_png=icon_png,
            license_title=self.license_title_edit.text().strip(),
            license_text=self.license_edit.toPlainText(),
            create_desktop_entry=self.desktop_check.isChecked(),
            desktop_entry_name=(
                self.desktop_name_edit.text().strip()
                or self.title_edit.text().strip()
            ),
            desktop_entry_exec=self.desktop_exec_edit.text().strip(),
        )


def _pixmap_to_png(pixmap) -> bytes:
    """Serialise a QPixmap to PNG bytes for embedding in the AppDir."""
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pixmap.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data
