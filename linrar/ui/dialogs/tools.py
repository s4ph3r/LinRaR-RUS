"""Organisational dialogs: profiles, passwords, favorites, properties, report."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ...core import report as report_module
from ...core.models import (
    ArchiveEntry,
    ArchiveInfo,
    CompressionMethod,
    format_size,
    format_size_short,
)
from ...core.passwords import PASSWORDS, PasswordEntry
from ...core.profiles import PROFILES, Profile
from ...core.settings import SETTINGS
from .. import icons, theme

_ROLE = Qt.ItemDataRole.UserRole


class ProfileDialog(QDialog):
    """Organise compression profiles (WinRAR's Options > Compression profiles)."""

    def __init__(self, parent=None, select: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Профили сжатия")
        self.setWindowIcon(icons.icon("add"))
        self.resize(600, 440)
        self.chosen: Optional[Profile] = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        left = QVBoxLayout()
        left.addWidget(QLabel("Профили"))
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._on_select)
        left.addWidget(self.list, 1)
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        self.detail = QGroupBox("Параметры")
        form = QFormLayout(self.detail)
        self.format_label = QLabel("-")
        self.method_label = QLabel("-")
        self.dict_label = QLabel("-")
        self.flags_label = QLabel("-")
        self.flags_label.setWordWrap(True)
        form.addRow("Формат", self.format_label)
        form.addRow("Метод", self.method_label)
        form.addRow("Словарь", self.dict_label)
        form.addRow("Параметры", self.flags_label)
        right.addWidget(self.detail)

        buttons = QVBoxLayout()
        for text, slot in (
            ("Сделать по умолчанию", self._set_default),
            ("Переименовать...", self._rename),
            ("Удалить", self._delete),
        ):
            button = QPushButton(text)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch(1)
        right.addLayout(buttons)
        right.addStretch(1)

        box = QDialogButtonBox()
        self.use_button = box.addButton(
            "Использовать этот профиль", QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.use_button.clicked.connect(self._use)
        close = box.addButton(QDialogButtonBox.StandardButton.Close)
        close.clicked.connect(self.reject)
        right.addWidget(box)

        layout.addLayout(right, 1)
        self._reload(select)

    def _reload(self, select: str = "") -> None:
        self.list.clear()
        for profile in PROFILES.load():
            label = profile.name + ("  (по умолчанию)" if profile.is_default else "")
            item = QListWidgetItem(icons.icon("add"), label)
            item.setData(_ROLE, profile.name)
            self.list.addItem(item)
            if profile.name == select:
                self.list.setCurrentItem(item)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)

    def _current(self) -> Optional[Profile]:
        item = self.list.currentItem()
        if item is None:
            return None
        return PROFILES.get(item.data(_ROLE))

    def _on_select(self) -> None:
        profile = self._current()
        if profile is None:
            return
        self.format_label.setText(profile.summary().split(",")[0])
        self.method_label.setText(CompressionMethod(profile.method).label)
        self.dict_label.setText(profile.dictionary_size or "(автоматически)")
        flags = []
        for label, value in (
            ("сплошной", profile.solid),
            ("запись восстановления", profile.recovery_record),
            ("SFX", profile.create_sfx),
            ("проверка после", profile.test_after),
            ("замок", profile.lock),
            ("удалить оригиналы", profile.delete_after),
            ("шифровать имена", profile.encrypt_headers),
        ):
            if value:
                flags.append(label)
        if profile.volume_size:
            flags.append(f"разделение на {format_size_short(profile.volume_size)}")
        self.flags_label.setText(", ".join(flags) or "(нет)")

    def _set_default(self) -> None:
        profile = self._current()
        if profile:
            PROFILES.set_default(profile.name)
            self._reload(profile.name)

    def _rename(self) -> None:
        profile = self._current()
        if profile is None:
            return
        name, ok = QInputDialog.getText(
            self, "Переименовать профиль", "Новое имя:", text=profile.name
        )
        if not ok or not name.strip() or name == profile.name:
            return
        PROFILES.remove(profile.name)
        profile.name = name.strip()
        PROFILES.upsert(profile)
        self._reload(profile.name)

    def _delete(self) -> None:
        profile = self._current()
        if profile is None:
            return
        if len(PROFILES.load()) <= 1:
            QMessageBox.information(
                self, "LinRAR", "Должен остаться хотя бы один профиль."
            )
            return
        reply = QMessageBox.question(
            self,
            "Удалить профиль",
            f"Удалить профиль '{profile.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            PROFILES.remove(profile.name)
            self._reload()

    def _use(self) -> None:
        self.chosen = self._current()
        if self.chosen is not None:
            self.accept()


class PasswordManagerDialog(QDialog):
    """WinRAR's Tools > Organize passwords."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Упорядочить пароли")
        self.setWindowIcon(icons.icon("key"))
        self.resize(600, 430)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.storage_label = QLabel(f"<b>Хранилище:</b> {PASSWORDS.backend_name}")
        layout.addWidget(self.storage_label)

        self.storage_note = QLabel()
        self.storage_note.setWordWrap(True)
        self._describe_storage()
        layout.addWidget(self.storage_note)

        self.table = QTreeWidget()
        self.table.setColumnCount(4)
        self.table.setHeaderLabels(["Label", "Применяется к", "Password", "Note"])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        header = self.table.header()
        header.setStretchLastSection(True)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 120)
        layout.addWidget(self.table, 1)

        self.show_check = QCheckBox("Показать пароли")
        self.show_check.toggled.connect(self._reload)
        layout.addWidget(self.show_check)

        row = QHBoxLayout()
        for text, slot in (
            ("Добавить...", self._add),
            ("Изменить...", self._edit),
            ("Удалить", self._remove),
        ):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        box.accepted.connect(self.accept)
        layout.addWidget(box)

        self._entries: list[PasswordEntry] = PASSWORDS.load()
        self._reload()

    def _describe_storage(self) -> None:
        """Say where the passwords really are, including after a demotion.

        The store falls back to LinRAR's own file when the keyring turns out
        not to work: a machine with ``secret-tool`` installed and no service
        behind it is common enough (headless boxes, minimal desktops,
        containers) and used to swallow every password saved.  Falling back
        silently would only trade one lie for another.
        """
        self.storage_label.setText(f"<b>Хранилище:</b> {PASSWORDS.backend_name}")
        if PASSWORDS.failure:
            self.storage_note.setText(
                PASSWORDS.failure
                + " Они обфусцированы, но <b>не зашифрованы</b>: любой, "
                "кто может читать ваш домашний каталог, может их извлечь."
            )
            self.storage_note.setObjectName("Warning")
        elif PASSWORDS.secure:
            self.storage_note.setText(
                "Пароли хранятся в связке ключей вашего рабочего стола и "
                "защищены вашим логином."
            )
            self.storage_note.setObjectName("Success")
        else:
            self.storage_note.setText(
                "Системная связка ключей не ответила, поэтому пароли хранятся в "
                "собственном файле настроек LinRAR. Они обфусцированы, но "
                "<b>не зашифрованы</b>: любой, кто может читать ваш домашний каталог, "
                "может их извлечь. Установите 'libsecret-tools' (secret-tool) и "
                "демон связки ключей для надлежащего хранения."
            )
            self.storage_note.setObjectName("Warning")
        self.storage_note.style().unpolish(self.storage_note)
        self.storage_note.style().polish(self.storage_note)

    def _reload(self) -> None:
        self._describe_storage()
        self.table.clear()
        for entry in self._entries:
            shown = entry.password if self.show_check.isChecked() else "•" * 8
            item = QTreeWidgetItem(
                self.table, [entry.label, entry.mask, shown, entry.note]
            )
            item.setIcon(0, icons.icon("key"))

    def _selected_index(self) -> int:
        item = self.table.currentItem()
        return self.table.indexOfTopLevelItem(item) if item else -1

    def _add(self) -> None:
        entry = self._prompt(PasswordEntry(label="", mask="*"))
        if entry:
            self._entries.append(entry)
            PASSWORDS.save(self._entries)
            self._reload()

    def _edit(self) -> None:
        index = self._selected_index()
        if index < 0:
            return
        entry = self._prompt(self._entries[index])
        if entry:
            self._entries[index] = entry
            PASSWORDS.save(self._entries)
            self._reload()

    def _remove(self) -> None:
        index = self._selected_index()
        if index < 0:
            return
        del self._entries[index]
        PASSWORDS.save(self._entries)
        self._reload()

    def _prompt(self, entry: PasswordEntry) -> Optional[PasswordEntry]:
        dialog = QDialog(self)
        dialog.setWindowTitle("Ввод пароля")
        form = QFormLayout(dialog)
        label_edit = QLineEdit(entry.label)
        mask_edit = QLineEdit(entry.mask or "*")
        mask_edit.setToolTip(
            "Маска имён файлов, для которых следует пробовать этот пароль, напр. backup*.rar"
        )
        password_edit = QLineEdit(entry.password)
        password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        note_edit = QLineEdit(entry.note)
        form.addRow("Label", label_edit)
        form.addRow("Применяется к", mask_edit)
        form.addRow("Password", password_edit)
        form.addRow("Note", note_edit)
        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(dialog.accept)
        box.rejected.connect(dialog.reject)
        form.addRow(box)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        if not label_edit.text().strip():
            QMessageBox.warning(self, "LinRAR", "Пожалуйста, введите метку.")
            return None
        return PasswordEntry(
            label=label_edit.text().strip(),
            mask=mask_edit.text().strip() or "*",
            password=password_edit.text(),
            note=note_edit.text().strip(),
        )


class FavoritesDialog(QDialog):
    """WinRAR's Favorites > Organize favorites."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Упорядочить избранное")
        self.setWindowIcon(icons.icon("folder"))
        self.resize(560, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.list = QListWidget()
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        for text, slot in (
            ("Добавить папку...", self._add_folder),
            ("Добавить архив...", self._add_archive),
            ("Удалить", self._remove),
            ("Вверх", self._up),
            ("Вниз", self._down),
        ):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

        box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        box.accepted.connect(self._save)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        for path in SETTINGS.favorites():
            self._append(path)

    def _append(self, path: str) -> None:
        is_dir = os.path.isdir(path)
        item = QListWidgetItem(
            icons.icon("folder" if is_dir else "archive-small"), path
        )
        if not os.path.exists(path):
            item.setForeground(QColor(theme.current().error))
            item.setToolTip("Это расположение больше не существует.")
        self.list.addItem(item)

    def _add_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Выберите папку")
        if path:
            self._append(path)

    def _add_archive(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self, "Выберите архив", "", "Все архивы (*.rar *.zip *.7z);;Все файлы (*)"
        )
        if path:
            self._append(path)

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def _move(self, delta: int) -> None:
        row = self.list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.list.count():
            return
        item = self.list.takeItem(row)
        self.list.insertItem(target, item)
        self.list.setCurrentRow(target)

    def _up(self) -> None:
        self._move(-1)

    def _down(self) -> None:
        self._move(1)

    def _save(self) -> None:
        SETTINGS.set_favorites(
            [self.list.item(i).text() for i in range(self.list.count())]
        )
        self.accept()


class PropertiesDialog(QDialog):
    """Per-item properties, for both disk files and archive members."""

    def __init__(
        self,
        parent,
        name: str,
        path: str,
        entry: Optional[ArchiveEntry] = None,
        archive: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{name} (Properties)")
        self.setWindowIcon(icons.icon("info"))
        self.resize(430, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)

        header = QHBoxLayout()
        icon_label = QLabel()
        # Whatever the file list drew for this row, so the two agree.  Asking
        # only "is it an archive member?" used to give every plain disk file a
        # folder icon, because a disk row carries no ArchiveEntry.
        is_dir = entry.is_dir if entry is not None else os.path.isdir(path)
        icon_label.setPixmap(icons.pixmap(_item_icon(name, is_dir), 48))
        header.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)
        title = QLabel(f"<b>{name}</b>")
        title.setWordWrap(True)
        header.addWidget(title, 1)
        layout.addLayout(header)

        group = QGroupBox("General")
        form = QFormLayout(group)
        form.setSpacing(4)

        if entry is not None:
            form.addRow("Расположение в архиве", _selectable(entry.parent or "(root)"))
            form.addRow("Archive", _selectable(archive))
            form.addRow("Type", QLabel("Folder" if entry.is_dir else "File"))
            if not entry.is_dir:
                form.addRow("Size", QLabel(f"{format_size(entry.size)} bytes "
                                           f"({format_size_short(entry.size)})"))
                form.addRow(
                    "Упакованный размер",
                    QLabel(f"{format_size(entry.packed_size)} bytes "
                           f"({format_size_short(entry.packed_size)})"),
                )
                form.addRow("Ratio", QLabel(f"{entry.ratio}%"))
                form.addRow("CRC32", _selectable(entry.crc or "-"))
            form.addRow(
                "Modified",
                QLabel(entry.mtime.strftime("%d %B %Y, %H:%M:%S") if entry.mtime else "-"),
            )
            form.addRow("Attributes", QLabel(entry.attributes or "-"))
            form.addRow("ОС-хост", QLabel(entry.host_os or "-"))
            form.addRow("Compression", QLabel(entry.method or "-"))
            form.addRow("Encrypted", QLabel("Yes" if entry.encrypted else "No"))
            if entry.link_target:
                form.addRow("Цель ссылки", _selectable(entry.link_target))
        else:
            form.addRow("Location", _selectable(os.path.dirname(path)))
            try:
                stat = os.stat(path, follow_symlinks=False)
                is_dir = os.path.isdir(path)
                form.addRow("Type", QLabel("Folder" if is_dir else "File"))
                if not is_dir:
                    form.addRow(
                        "Size",
                        QLabel(f"{format_size(stat.st_size)} bytes "
                               f"({format_size_short(stat.st_size)})"),
                    )
                form.addRow(
                    "Modified",
                    QLabel(datetime.fromtimestamp(stat.st_mtime)
                           .strftime("%d %B %Y, %H:%M:%S")),
                )
                form.addRow(
                    "Accessed",
                    QLabel(datetime.fromtimestamp(stat.st_atime)
                           .strftime("%d %B %Y, %H:%M:%S")),
                )
                import stat as stat_module

                form.addRow("Permissions", QLabel(stat_module.filemode(stat.st_mode)))
                form.addRow("Owner", QLabel(_owner(stat.st_uid, stat.st_gid)))
                if os.path.islink(path):
                    form.addRow("Симлинк на", _selectable(os.readlink(path)))
                if is_dir:
                    form.addRow("Contains", QLabel(_folder_summary(path)))
            except OSError as exc:
                form.addRow("Error", QLabel(str(exc)))

        layout.addWidget(group)
        layout.addStretch(1)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        box.rejected.connect(self.reject)
        box.accepted.connect(self.accept)
        layout.addWidget(box)


class ReportDialog(QDialog):
    """WinRAR's Tools > Generate report."""

    def __init__(self, parent, info: ArchiveInfo) -> None:
        super().__init__(parent)
        self.setWindowTitle("Сформировать отчёт")
        self.setWindowIcon(icons.icon("view"))
        self.resize(680, 520)
        self.info = info

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        row = QHBoxLayout()
        row.addWidget(QLabel("Format"))
        self.format_combo = QComboBox()
        self.format_combo.addItems(list(report_module.FORMATS.keys()))
        self.format_combo.currentIndexChanged.connect(self._refresh)
        row.addWidget(self.format_combo)
        self.folders_check = QCheckBox("Включать папки")
        self.folders_check.setChecked(True)
        self.folders_check.toggled.connect(self._refresh)
        row.addWidget(self.folders_check)
        row.addStretch(1)
        layout.addLayout(row)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(QFont("monospace", 8))
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.preview, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        copy = QPushButton("Копировать в буфер обмена")
        copy.clicked.connect(self._copy)
        save = QPushButton("Сохранить как...")
        save.setDefault(True)
        save.clicked.connect(self._save)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        for button in (copy, save, close):
            buttons.addWidget(button)
        layout.addLayout(buttons)

        self._refresh()

    def _generate(self) -> str:
        _ext, func = report_module.FORMATS[self.format_combo.currentText()]
        return func(self.info, self.folders_check.isChecked())

    def _refresh(self) -> None:
        self.preview.setPlainText(self._generate())

    def _copy(self) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._generate())
        QMessageBox.information(self, "LinRAR", "Отчёт скопирован в буфер обмена.")

    def _save(self) -> None:
        label = self.format_combo.currentText()
        ext, _func = report_module.FORMATS[label]
        stem = os.path.splitext(os.path.basename(self.info.path))[0]
        default = os.path.join(
            os.path.dirname(self.info.path), f"{stem}-report.{ext}"
        )
        path, _f = QFileDialog.getSaveFileName(self, "Сохранить отчёт", default, label)
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self._generate())
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось сохранить отчёт.\n\n{exc}")
            return
        QMessageBox.information(self, "LinRAR", f"Отчёт сохранён в:\n{path}")


def _item_icon(name: str, is_dir: bool) -> str:
    """The icon the file list would draw for this name."""
    from ..filelist import ListingItem

    return ListingItem(name=name, path="", is_dir=is_dir).icon_name


def _selectable(text: str) -> QLabel:
    label = QLabel(text or "-")
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _owner(uid: int, gid: int) -> str:
    try:
        import grp
        import pwd

        user = pwd.getpwuid(uid).pw_name
        group = grp.getgrgid(gid).gr_name
        return f"{user}:{group}"
    except (ImportError, KeyError):
        return f"{uid}:{gid}"


def _folder_summary(path: str) -> str:
    files = folders = 0
    total = 0
    for root, dirs, names in os.walk(path):
        folders += len(dirs)
        files += len(names)
        for name in names:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
        if files > 20000:
            return f"{files}+ files (stopped counting)"
    return f"{files} files, {folders} folders, {format_size_short(total)}"
