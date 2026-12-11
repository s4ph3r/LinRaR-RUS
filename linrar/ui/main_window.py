"""The LinRAR main window: file manager and archive browser in one."""

from __future__ import annotations

import fnmatch
import getpass
import os
import shlex
import shutil
import tempfile
from datetime import datetime
from typing import Callable, Optional

from PyQt6.QtCore import QSize, Qt, QUrl
from PyQt6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.backends.base import TaskContext
from ..core.models import (
    ArchiveFormat,
    ArchiveInfo,
    CompressOptions,
    ExtractOptions,
    OperationError,
    OverwriteMode,
    PasswordRequired,
    UpdateMode,
    format_size,
    format_size_short,
)
from ..core import sfx
from ..core.profiles import PROFILES, Profile
from ..core import diagnose, elevation, filetypes, packages
from ..core.registry import (
    REGISTRY,
    detect_format,
    first_volume,
    looks_like_archive,
)
from ..core.settings import DEFAULT_TOOLBAR, SETTINGS
from ..core.tasks import Task
from . import icons, policy, theme
from .dialogs.archive import ArchiveDialog
from .dialogs.conflict import resolve_conflicts
from .dialogs.convert import ConvertDialog
from .dialogs.customize import CustomizeDialog
from .dialogs.dependencies import DependenciesDialog
from .dialogs.extract import ExtractDialog
from .dialogs.sfx import SfxDialog, SfxKindDialog
from .dialogs.tools import (
    FavoritesDialog,
    PasswordManagerDialog,
    ProfileDialog,
    PropertiesDialog,
    ReportDialog,
)
from .dialogs.wizard import WizardDialog
from .dialogs.misc import (
    AboutDialog,
    BenchmarkDialog,
    CommentDialog,
    FindDialog,
    HelpDialog,
    InfoDialog,
    SettingsDialog,
    ViewerDialog,
)
from .dialogs.password import PasswordDialog
from .dialogs.problem import ProblemDialog
from .dialogs.progress import ProgressDialog
from . import filelist
from .filelist import FileBrowser, FileListModel, ListingItem
from .foldertree import FolderTree

#: Everything the toolbar can hold: key, action attribute, short caption.
#: The Customize dialog offers exactly this list, in this order.
TOOLBAR_CATALOGUE: list[tuple[str, str, str]] = [
    ("add", "act_add", "Добавить"),
    ("extract_to", "act_extract_to", "Извлечь..."),
    ("extract_here", "act_extract_here", "Извлечь"),
    ("test", "act_test", "Тест"),
    ("view", "act_view", "Просмотр"),
    ("delete", "act_delete", "Удалить"),
    ("rename", "act_rename", "Переименовать"),
    ("find", "act_find", "Поиск"),
    ("wizard", "act_wizard", "Мастер"),
    ("info", "act_info", "Информация"),
    ("properties", "act_properties", "Свойства"),
    ("repair", "act_repair", "Восстановить"),
    ("comment", "act_comment", "Комментарий"),
    ("protect", "act_protect", "Защита"),
    ("lock", "act_lock", "Заблокировать"),
    ("sfx", "act_sfx", "SFX"),
    ("convert", "act_convert_archives", "Конвертировать"),
    ("report", "act_report", "Отчёт"),
    ("checksums", "act_checksums", "Контрольные суммы"),
    ("open", "act_open", "Открыть"),
    ("close", "act_close", "Закрыть"),
    ("back", "act_back", "Назад"),
    ("forward", "act_forward", "Вперёд"),
    ("up", "act_up", "Вверх"),
    ("refresh", "act_refresh", "Обновить"),
    ("new_folder", "act_new_folder", "Новая папка"),
    ("change_folder", "act_change_folder", "Папка"),
    ("favorite", "act_add_favorite", "Избранное"),
    ("password", "act_password", "Пароль"),
    ("passwords", "act_passwords", "Пароли"),
    ("profiles", "act_profiles", "Профили"),
    ("benchmark", "act_benchmark", "Тест скорости"),
    ("dependencies", "act_dependencies", "Зависимости"),
    ("settings", "act_settings", "Настройки"),
    ("customize", "act_customize", "Настроить"),
    ("help", "act_help_topics", "Справка"),
    ("update", "act_check_updates", "Обновление"),
    ("themes", "act_themes", "Темы"),
]

TOOLBAR_STYLES: dict[str, Qt.ToolButtonStyle] = {
    "under": Qt.ToolButtonStyle.ToolButtonTextUnderIcon,
    "beside": Qt.ToolButtonStyle.ToolButtonTextBesideIcon,
    "icon": Qt.ToolButtonStyle.ToolButtonIconOnly,
    "text": Qt.ToolButtonStyle.ToolButtonTextOnly,
}
TOOLBAR_STYLE_LABELS = {
    "under": "Текст под значком",
    "beside": "Текст сбоку от значка",
    "icon": "Только значки",
    "text": "Только текст",
}
TOOLBAR_ICON_SIZES = (16, 24, 32, 48)

#: How many folders Back remembers, and how many folders keep a remembered
#: cursor position.  Both are bounded so a long session cannot grow without
#: limit; both are far more than anybody walks back through by hand.
_HISTORY_DEPTH = 64
_SELECTION_MEMORY = 200


class MainWindow(QMainWindow):
    """The application shell: a disk browser that turns into an archive browser."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("LinRAR")
        self.setWindowIcon(icons.icon("app"))
        self.resize(940, 620)
        self.setAcceptDrops(True)

        # -- state --
        self.current_folder: str = SETTINGS.get("places/last_folder")
        if not os.path.isdir(self.current_folder):
            self.current_folder = os.path.expanduser("~")
        self.archive_path: Optional[str] = None
        self.archive_info: Optional[ArchiveInfo] = None
        self.archive_folder: str = ""
        self.password: Optional[str] = None
        self._filter: Optional[Callable[[ListingItem], bool]] = None
        self._task: Optional[Task] = None
        self._background_tasks: list[Task] = []
        self._temp_dirs: list[str] = []
        self._pending_cut: list[str] = []
        self._pending_profile: Optional[Profile] = None
        # -- navigation --
        self._back: list[str] = []
        self._forward: list[str] = []
        #: folder -> the row that was current there, so stepping back into a
        #: folder puts the cursor where it was rather than at the top.
        self._selection_memory: dict[str, str] = {}
        #: The disk tree is built once and revealed thereafter; rebuilding it
        #: on every folder change would collapse everything the user opened.
        self._tree_ready = False

        # The body must exist before the menus: the file-list and column menus
        # are built from the live view.
        self._build_actions()
        self._build_body()
        self._build_menus()
        self._build_toolbar()
        self._build_status_bar()
        # Anything an administrator locked must not look clickable.
        self._apply_policy()

        geometry = SETTINGS.load_geometry("main")
        if geometry:
            self.restoreGeometry(geometry)
        splitter_state = SETTINGS.load_geometry("splitter")
        if splitter_state:
            self.splitter.restoreState(splitter_state)

        self.navigate_to(self.current_folder)
        # Every saved appearance choice is applied on the way in.
        self.apply_layout()
        self.apply_view_options()
        self.sort_by(
            int(SETTINGS.get("view/sort_column")),
            bool(SETTINGS.get("view/sort_descending")),
        )

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    def _act(
        self,
        text: str,
        icon: str = "",
        shortcut: str = "",
        slot: Optional[Callable] = None,
        tip: str = "",
        checkable: bool = False,
    ) -> QAction:
        action = QAction(text, self)
        if icon:
            action.setIcon(icons.icon(icon))
            # Remembered so every action can be re-iconed when the theme flips.
            action.setProperty("iconName", icon)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        if slot:
            action.triggered.connect(slot)
        action.setStatusTip(tip or text.replace("&", ""))
        action.setCheckable(checkable)
        return action

    def _build_actions(self) -> None:
        self.act_add = self._act(
            "&Добавить файлы в архив", "add", "Alt+A", self.cmd_add,
            "Добавить выбранные файлы в архив",
        )
        self.act_extract_to = self._act(
            "&Извлечь в указанную папку", "extract-to", "Alt+E", self.cmd_extract_to,
            "Извлечь файлы в выбранную папку",
        )
        self.act_extract_here = self._act(
            "Извлечь в текущую папку", "extract", "Alt+W",
            self.cmd_extract_here,
        )
        self.act_test = self._act(
            "&Тест архива", "test", "Alt+T", self.cmd_test,
            "Проверить архив на ошибки",
        )
        self.act_view = self._act(
            "&Просмотр файла", "view", "Alt+V", self.cmd_view,
            "Показать содержимое выбранного файла",
        )
        self.act_delete = self._act(
            "&Удалить файлы", "delete", "Del", self.cmd_delete,
        )
        self.act_rename = self._act("П&ереименовать файл", "", "F2", self.cmd_rename)
        self.act_find = self._act(
            "&Найти файлы", "find", "Ctrl+F", self.cmd_find,
        )
        self.act_wizard = self._act(
            "&Мастер", "wizard", "", self.cmd_wizard,
            "Пошаговая помощь с типовыми задачами",
        )
        self.act_info = self._act(
            "&Информация", "info", "Alt+I", self.cmd_info,
            "Показать информацию об архиве",
        )
        self.act_repair = self._act(
            "&Восстановить архив", "repair", "Alt+R", self.cmd_repair,
        )
        self.act_comment = self._act(
            "&Комментарий архива", "comment", "Alt+M", self.cmd_comment,
        )
        self.act_protect = self._act(
            "&Защита архива", "protect", "Alt+P", self.cmd_protect,
            "Добавить запись восстановления, чтобы можно было исправить повреждения",
        )
        self.act_sfx = self._act(
            "Конвертировать архив в &SFX", "sfx", "Alt+S", self.cmd_sfx,
            "Сделать архив самораспаковывающимся: AppImage или RAR .sfx",
        )
        self.act_help_topics = self._act(
            "&Темы справки", "help", "F1", self.cmd_help_topics,
            "Как использовать LinRAR",
        )
        self.act_shortcuts = self._act(
            "&Горячие клавиши", "", "Shift+F1", self.cmd_shortcuts
        )
        self.act_check_updates = self._act(
            "&Проверить обновления...", "download", "", self.cmd_check_updates,
            "Проверить, вышла ли новая версия LinRAR",
        )
        self.act_lock = self._act(
            "&Защита паролем", "lock", "", self.cmd_lock,
            "Запретить любые дальнейшие изменения архива",
        )
        self.act_password = self._act(
            "&Пароль по умолчанию", "key", "Ctrl+P", self.cmd_password,
        )

        self.act_open = self._act(
            "&Открыть архив...", "archive-small", "Ctrl+O", self.cmd_open_archive
        )
        self.act_close = self._act("&Закрыть архив", "", "Ctrl+W", self.close_archive)
        self.act_up = self._act("&На уровень выше", "up", "Backspace", self.go_up)
        self.act_back = self._act(
            "&Назад", "back", "Alt+Left", self.go_back,
            "Вернуться в папку, откуда вы пришли",
        )
        self.act_forward = self._act(
            "&Вперёд", "forward", "Alt+Right", self.go_forward,
            "Идти вперёд снова после шага назад",
        )
        self.act_refresh = self._act(
            "&Обновить", "refresh", "F5", self.refresh,
            "Перечитать папку и сбросить фильтр поиска",
        )
        self.act_focus_address = self._act(
            "&Панель адреса", "", "Ctrl+L", self.cmd_focus_address,
            "Введите путь для перехода",
        )
        self.act_select_all = self._act(
            "В&ыделить всё", "", "Ctrl+A", self.cmd_select_all
        )
        self.act_exit = self._act("&Выход", "", "Ctrl+Q", self.close)

        self.act_show_tree = self._act(
            "&Дерево папок", "", "Ctrl+T", self.toggle_tree, checkable=True
        )
        self.act_show_tree.setChecked(SETTINGS.get("view/show_tree"))
        self.act_show_comment = self._act(
            "&Панель комментария", "", "", self.toggle_comment, checkable=True
        )
        self.act_show_comment.setChecked(SETTINGS.get("view/show_comment"))
        self.act_toolbar_text = self._act(
            "&Текст кнопок панели", "", "", self.toggle_toolbar_text, checkable=True
        )
        self.act_toolbar_text.setChecked(SETTINGS.get("toolbar/style") != "icon")
        self.act_show_hidden = self._act(
            "&Скрытые файлы", "", "Ctrl+H", self.toggle_hidden, checkable=True
        )
        self.act_show_hidden.setChecked(SETTINGS.get("view/show_hidden"))

        # -- appearance --
        #
        # One command, one button.  There used to be a light/dark switch beside
        # this and a submenu listing every theme, which meant three ways to
        # change one setting and two of them showing only two of the twelve
        # themes.  The manager is the one place a theme is chosen, and it
        # previews what it is about to do -- which a switch never could.
        self.act_themes = self._act(
            "&Темы...", "themes", "Ctrl+Shift+M", self.cmd_themes,
            "Выберите тему или установите загруженную",
        )

        self.act_settings = self._act("&Настройки...", "", "Ctrl+S", self.cmd_settings)
        self.act_dependencies = self._act(
            "&Зависимости...", "package", "", self.cmd_dependencies,
            "Установка или удаление инструментов командной строки, используемых LinRAR",
        )

        # -- selection (WinRAR's grey +, -, * on the numeric keypad) --
        self.act_select_group = self._act(
            "&Группа...", "", "+", self.cmd_select_group
        )
        self.act_deselect_group = self._act(
            "&Снять группу...", "", "-", self.cmd_deselect_group
        )
        self.act_invert = self._act(
            "&Инвертировать выделение", "", "*", self.cmd_invert_selection
        )

        # -- file manager operations --
        self.act_new_folder = self._act(
            "&Новая папка", "folder", "F7", self.cmd_new_folder
        )
        self.act_copy = self._act("&Копировать", "", "Ctrl+C", self.cmd_copy)
        self.act_cut = self._act("Вы&резать", "", "Ctrl+X", self.cmd_cut)
        self.act_paste = self._act("&Вставить", "", "Ctrl+V", self.cmd_paste)
        self.act_copy_path = self._act(
            "&Копировать путь в буфер обмена", "", "Ctrl+Shift+C", self.cmd_copy_path
        )
        self.act_properties = self._act(
            "&Свойства", "info", "Alt+Return", self.cmd_properties
        )

        # -- new commands --
        self.act_convert_archives = self._act(
            "&Конвертировать архивы...", "convert", "Alt+Q", self.cmd_convert_archives,
            "Конвертировать архивы в другой формат",
        )
        self.act_report = self._act(
            "&Сформировать отчёт...", "view", "Alt+G", self.cmd_report,
            "Сохранить список содержимого архива",
        )
        self.act_checksums = self._act(
            "&Контрольные суммы...", "test", "Ctrl+K", self.cmd_checksums,
            "CRC32, MD5 and SHA digests for the selected files",
        )
        self.act_profiles = self._act(
            "&Профили сжатия...", "add", "Alt+C", self.cmd_profiles
        )
        self.act_passwords = self._act(
            "&Упорядочить пароли...", "key", "", self.cmd_passwords
        )
        self.act_organize_favorites = self._act(
            "&Упорядочить избранное...", "folder", "Alt+O", self.cmd_organize_favorites
        )
        self.act_recovery_volumes = self._act(
            "&Томы восстановления...", "protect", "", self.cmd_recovery_volumes,
            "Создать .rev файлы, которые могут восстановить отсутствующие тома",
        )
        self.act_reconstruct = self._act(
            "&Восстановить отсутствующие тома", "repair", "", self.cmd_reconstruct,
            "Восстановить отсутствующие части набора томов из .rev файлов",
        )
        self.act_save_as = self._act(
            "&Сохранить файл как...", "", "Ctrl+Shift+S", self.cmd_save_as,
            "Сохранить выбранный файл из архива на диск",
        )

        # -- file list view modes --
        self.view_mode_actions: dict[str, QAction] = {}
        view_group = QActionGroup(self)
        view_group.setExclusive(True)
        saved_mode = SETTINGS.get("view/mode")
        for index, name in enumerate(filelist.VIEW_MODES):
            action = self._act(
                filelist.VIEW_LABELS[name], "", f"Ctrl+{index + 1}",
                lambda _c=False, m=name: self.set_view_mode(m),
                f"Показать список файлов как {filelist.VIEW_LABELS[name].replace('&', '').lower()}",
                checkable=True,
            )
            action.setChecked(name == saved_mode)
            view_group.addAction(action)
            self.view_mode_actions[name] = action

        # -- customization --
        self.act_customize = self._act(
            "&Настроить...", "settings", "Ctrl+U", self.cmd_customize,
            "Выбор кнопок панели, стиля списка файлов и макета окна",
        )
        self.act_reset_layout = self._act(
            "&Сбросить интерфейс", "refresh", "", self.cmd_reset_layout,
            "Вернуть панель, список файлов и макет к настройкам по умолчанию",
        )
        self.act_show_toolbar = self._act(
            "&Панель инструментов", "", "", self.toggle_toolbar, checkable=True
        )
        self.act_show_toolbar.setChecked(SETTINGS.get("view/show_toolbar"))
        self.act_show_address = self._act(
            "&Панель адреса", "", "", self.toggle_address_bar, checkable=True
        )
        self.act_show_address.setChecked(SETTINGS.get("view/show_address"))
        self.act_show_status = self._act(
            "&Строка состояния", "", "", self.toggle_status_bar, checkable=True
        )
        self.act_show_status.setChecked(SETTINGS.get("view/show_status"))
        self.act_grid_lines = self._act(
            "&Разделители строк", "", "", self.toggle_grid_lines, checkable=True
        )
        self.act_grid_lines.setChecked(SETTINGS.get("view/grid_lines"))
        self.act_alternate_rows = self._act(
            "&Чередующиеся цвета строк", "", "", self.toggle_alternate_rows,
            checkable=True,
        )
        self.act_alternate_rows.setChecked(SETTINGS.get("view/alternate_rows"))

        self.tree_side_actions: dict[str, QAction] = {}
        tree_group = QActionGroup(self)
        for side, label in (("left", "&Слева"),
                            ("right", "&Справа")):
            action = self._act(
                label, "", "", lambda _c=False, s=side: self.set_tree_side(s),
                checkable=True,
            )
            action.setChecked(SETTINGS.get("view/tree_side") == side)
            tree_group.addAction(action)
            self.tree_side_actions[side] = action

        self.comment_side_actions: dict[str, QAction] = {}
        comment_group = QActionGroup(self)
        for side, label in (("bottom", "Панель комментария &снизу"),
                            ("top", "Панель комментария &сверху")):
            action = self._act(
                label, "", "",
                lambda _c=False, s=side: self.set_comment_side(s),
                checkable=True,
            )
            action.setChecked(SETTINGS.get("view/comment_side") == side)
            comment_group.addAction(action)
            self.comment_side_actions[side] = action
        self.act_benchmark = self._act("&Тестирование", "test", "", self.cmd_benchmark)
        self.act_about = self._act("&О программе LinRAR", "app", "", self.cmd_about)
        self.act_add_favorite = self._act(
            "&Добавить в избранное", "", "Ctrl+D", self.cmd_add_favorite
        )

    def _build_menus(self) -> None:
        bar = self.menuBar()

        file_menu = bar.addMenu("&Файл")
        file_menu.addAction(self.act_open)
        # The archives opened lately, which is almost always where the next
        # one is: the address bar's history only ever held folders.
        self.recent_menu = file_menu.addMenu(
            icons.icon("archive-small"), "&Недавние"
        )
        self.recent_menu.menuAction().setProperty("iconName", "archive-small")
        self._rebuild_recent()
        file_menu.addAction(self.act_close)
        file_menu.addSeparator()
        file_menu.addAction(self.act_back)
        file_menu.addAction(self.act_forward)
        file_menu.addAction(self.act_up)
        file_menu.addAction(self.act_refresh)
        # Ctrl+D belongs to "Add to favorites", as it does in WinRAR; two
        # actions sharing a shortcut means Qt fires neither of them.
        self.act_change_folder = self._act(
            "&Перейти к папке...", "disk", "Ctrl+G", self.cmd_change_folder
        )
        file_menu.addAction(self.act_change_folder)
        file_menu.addAction(self.act_focus_address)
        file_menu.addSeparator()
        file_menu.addAction(self.act_select_all)
        file_menu.addAction(self.act_select_group)
        file_menu.addAction(self.act_deselect_group)
        file_menu.addAction(self.act_invert)
        file_menu.addSeparator()
        file_menu.addAction(self.act_copy_path)
        file_menu.addAction(self.act_password)
        file_menu.addSeparator()
        file_menu.addAction(self.act_exit)

        # Commands: what can be done to the archive or the selection, in
        # WinRAR's order.  Every entry appears in exactly one menu: a command
        # offered twice reads as two different commands.
        commands = bar.addMenu("&Команды")
        for action in (
            self.act_add,
            self.act_extract_to,
            self.act_extract_here,
            self.act_test,
            self.act_view,
            self.act_save_as,
            self.act_delete,
            self.act_rename,
        ):
            commands.addAction(action)
        commands.addSeparator()
        for action in (
            self.act_new_folder,
            self.act_copy,
            self.act_cut,
            self.act_paste,
        ):
            commands.addAction(action)
        commands.addSeparator()
        for action in (
            self.act_find,
            self.act_info,
            self.act_properties,
            self.act_comment,
        ):
            commands.addAction(action)
        commands.addSeparator()
        commands.addAction(self.act_protect)
        commands.addAction(self.act_lock)
        commands.addAction(self.act_sfx)
        volume_menu = commands.addMenu(icons.icon("protect"), "&Тома")
        volume_menu.menuAction().setProperty("iconName", "protect")
        volume_menu.addAction(self.act_recovery_volumes)
        volume_menu.addAction(self.act_reconstruct)

        # Tools: what is done to archives from the outside, in bulk, or to
        # LinRAR itself.
        tools = bar.addMenu("&Сервис")
        tools.addAction(self.act_wizard)
        tools.addSeparator()
        tools.addAction(self.act_convert_archives)
        tools.addAction(self.act_repair)
        tools.addAction(self.act_report)
        tools.addAction(self.act_checksums)
        tools.addSeparator()
        tools.addAction(self.act_passwords)
        tools.addSeparator()
        tools.addAction(self.act_benchmark)
        tools.addAction(self.act_dependencies)

        self.favorites_menu = bar.addMenu("&Избранное")
        self._rebuild_favorites()

        options = bar.addMenu("&Параметры")
        options.addAction(self.act_settings)
        options.addAction(self.act_profiles)
        options.addAction(self.act_customize)
        options.addSeparator()

        view_menu = options.addMenu("&Список файлов")
        for action in self.view_mode_actions.values():
            view_menu.addAction(action)
        view_menu.addSeparator()
        self.sort_menu = view_menu.addMenu("&Сортировать по")
        self._build_sort_menu()
        self.columns_menu = view_menu.addMenu("&Столбцы")
        self._build_columns_menu()
        view_menu.addSeparator()
        view_menu.addAction(self.act_grid_lines)
        view_menu.addAction(self.act_alternate_rows)
        view_menu.addAction(self.act_show_hidden)

        layout_menu = options.addMenu("&Макет")
        layout_menu.addAction(self.act_show_toolbar)
        layout_menu.addAction(self.act_show_address)
        layout_menu.addAction(self.act_show_status)
        layout_menu.addSeparator()
        layout_menu.addAction(self.act_show_tree)
        for action in self.tree_side_actions.values():
            layout_menu.addAction(action)
        layout_menu.addSeparator()
        layout_menu.addAction(self.act_show_comment)
        for action in self.comment_side_actions.values():
            layout_menu.addAction(action)
        layout_menu.addSeparator()
        layout_menu.addAction(self.act_toolbar_text)
        layout_menu.addAction(self.act_reset_layout)

        options.addAction(self.act_themes)

        help_menu = bar.addMenu("&Справка")
        help_menu.addAction(self.act_help_topics)
        help_menu.addAction(self.act_shortcuts)
        help_menu.addSeparator()
        help_menu.addAction(self.act_check_updates)
        help_menu.addAction(self.act_about)

        # The one appearance control, in the menu bar's corner: always in the
        # same place, whatever the user does to the toolbar.
        self.themes_button = QToolButton()
        self.themes_button.setObjectName("CornerButton")
        self.themes_button.setDefaultAction(self.act_themes)
        self.themes_button.setIconSize(QSize(18, 18))
        self.themes_button.setAutoRaise(True)
        self.themes_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        bar.setCornerWidget(self.themes_button, Qt.Corner.TopRightCorner)

    def _build_sort_menu(self) -> None:
        from .filelist import HEADERS

        self.sort_menu.clear()
        self.sort_actions: dict[int, QAction] = {}
        group = QActionGroup(self)
        current = int(SETTINGS.get("view/sort_column"))
        for column, label in enumerate(HEADERS):
            action = self.sort_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(column == current)
            action.triggered.connect(
                lambda _c=False, col=column: self.sort_by(col)
            )
            group.addAction(action)
            self.sort_actions[column] = action
        self.sort_menu.addSeparator()
        self.act_sort_descending = self.sort_menu.addAction("&По убыванию")
        self.act_sort_descending.setCheckable(True)
        self.act_sort_descending.setChecked(
            bool(SETTINGS.get("view/sort_descending"))
        )
        self.act_sort_descending.triggered.connect(
            lambda checked: self.sort_by(int(SETTINGS.get("view/sort_column")),
                                         checked)
        )

    def sort_by(self, column: int, descending: Optional[bool] = None) -> None:
        """Sort the listing, and remember the choice for the next launch."""
        if descending is None:
            descending = bool(SETTINGS.get("view/sort_descending"))
        SETTINGS.set("view/sort_column", column)
        SETTINGS.set("view/sort_descending", bool(descending))
        order = (
            Qt.SortOrder.DescendingOrder if descending
            else Qt.SortOrder.AscendingOrder
        )
        self.list_view.sortByColumn(column, order)
        action = getattr(self, "sort_actions", {}).get(column)
        if action is not None:
            action.setChecked(True)
        if hasattr(self, "act_sort_descending"):
            self.act_sort_descending.setChecked(bool(descending))

    def _on_sort_changed(self, column: int, order) -> None:
        """The user clicked a column header."""
        SETTINGS.set("view/sort_column", column)
        SETTINGS.set("view/sort_descending", order == Qt.SortOrder.DescendingOrder)
        action = getattr(self, "sort_actions", {}).get(column)
        if action is not None:
            action.setChecked(True)
        if hasattr(self, "act_sort_descending"):
            self.act_sort_descending.setChecked(
                order == Qt.SortOrder.DescendingOrder
            )

    def _build_columns_menu(self) -> None:
        from .filelist import HEADERS

        self.columns_menu.clear()
        for column, label in enumerate(HEADERS):
            if column == 0:
                continue  # the Name column is mandatory
            action = self.columns_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(not self.list_view.isColumnHidden(column))
            action.triggered.connect(
                lambda checked, col=column: self.list_view.setColumnHidden(
                    col, not checked
                )
            )

    def _build_toolbar(self) -> None:
        self.toolbar = QToolBar("Main")
        self.toolbar.setObjectName("MainToolBar")
        self.toolbar.setMovable(False)
        self.addToolBar(self.toolbar)

        # Every action the toolbar may show, by the key the settings store.
        self.action_registry: dict[str, QAction] = {
            key: getattr(self, attribute)
            for key, attribute, _caption in TOOLBAR_CATALOGUE
            if hasattr(self, attribute)
        }
        self.toolbar_captions: dict[str, str] = {
            key: caption for key, _attribute, caption in TOOLBAR_CATALOGUE
        }
        self.rebuild_toolbar()

    def rebuild_toolbar(self) -> None:
        """Fill the toolbar from the saved item list, order and button style."""
        self.toolbar.clear()

        size = int(SETTINGS.get("toolbar/icon_size"))
        self.toolbar.setIconSize(QSize(size, size))
        style = TOOLBAR_STYLES.get(
            SETTINGS.get("toolbar/style"),
            Qt.ToolButtonStyle.ToolButtonTextUnderIcon,
        )
        self.toolbar.setToolButtonStyle(style)

        items = SETTINGS.string_list("toolbar/items") or list(DEFAULT_TOOLBAR)
        for key in items:
            if key == "|":
                self.toolbar.addSeparator()
                continue
            action = self.action_registry.get(key)
            if action is None:
                continue  # a key from a newer version, or a dropped command
            # A QToolButton renders the action's *icon text*, so the short
            # caption has to go there; setting the button's text is overwritten.
            action.setIconText(
                self.toolbar_captions.get(key) or action.text().replace("&", "")
            )
            self.toolbar.addAction(action)
            button = self.toolbar.widgetForAction(action)
            if isinstance(button, QToolButton):
                button.setToolButtonStyle(style)
                if key == "dependencies":
                    # Called out on the bar: it is how missing tools get fixed.
                    button.setObjectName("DependencyButton")

        self.update_dependency_state()

    def update_dependency_state(self) -> None:
        """Flag the Dependencies button when a required tool is missing.

        Asks only where the tools are, never what version they are: running
        each of them to find out is what the Dependencies window is for, and
        doing it here cost a burst of process launches every time the toolbar
        was rebuilt.
        """
        missing = packages.missing_essentials()
        icon_name = "package-alert" if missing else "package"
        self.act_dependencies.setIcon(icons.icon(icon_name))
        self.act_dependencies.setProperty("iconName", icon_name)
        self.act_dependencies.setToolTip(
            "Отсутствует: " + ", ".join(missing) + ", нажмите, чтобы установить"
            if missing
            else "Установка или удаление инструментов командной строки, используемых LinRAR"
        )
        button = self.toolbar.widgetForAction(self.act_dependencies)
        if isinstance(button, QToolButton):
            button.setObjectName(
                "DependencyAlertButton" if missing else "DependencyButton"
            )
            button.style().unpolish(button)
            button.style().polish(button)

    def _build_body(self) -> None:
        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # -- address bar --
        address = QWidget()
        address.setObjectName("AddressBar")
        self.address_bar = address
        address_layout = QHBoxLayout(address)
        address_layout.setContentsMargins(4, 3, 4, 3)
        address_layout.setSpacing(4)

        self.up_button = QToolButton()
        self.up_button.setDefaultAction(self.act_up)
        self.up_button.setIconSize(QSize(20, 20))
        self.up_button.setAutoRaise(True)
        address_layout.addWidget(self.up_button)

        self.path_combo = QComboBox()
        self.path_combo.setEditable(True)
        self.path_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.path_combo.lineEdit().returnPressed.connect(self._on_path_entered)
        self.path_combo.activated.connect(self._on_path_activated)
        address_layout.addWidget(self.path_combo, 1)
        outer.addWidget(address)

        # -- splitter: tree | (list + comment) --
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.tree = FolderTree()
        self.tree.folderSelected.connect(self._on_tree_folder)
        self.splitter.addWidget(self.tree)

        right = QSplitter(Qt.Orientation.Vertical)
        self.list_view = FileBrowser()
        self.model = FileListModel(self)
        self.list_view.setModel(self.model)
        self.list_view.activatedItem.connect(self._on_item_activated)
        self.list_view.customContextMenuRequested.connect(self._show_context_menu)
        self.list_view.selectionModel().selectionChanged.connect(
            self._update_status
        )
        self.list_view.details.header().sortIndicatorChanged.connect(
            self._on_sort_changed
        )
        # Dragging a member out of an archive means unpacking it first; the
        # model asks for that here rather than knowing anything about backends.
        self.model.drag_paths = self._paths_for_drag
        right.addWidget(self.list_view)

        self.comment_pane = QPlainTextEdit()
        self.comment_pane.setReadOnly(True)
        self.comment_pane.setMaximumHeight(120)
        self.comment_pane.setPlaceholderText("Комментарий архива")
        right.addWidget(self.comment_pane)
        right.setStretchFactor(0, 1)
        right.setStretchFactor(1, 0)
        self.right_splitter = right

        self.splitter.addWidget(right)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([210, 730])
        outer.addWidget(self.splitter, 1)

        self.setCentralWidget(central)

        self.tree.setVisible(SETTINGS.get("view/show_tree"))
        self.comment_pane.setVisible(SETTINGS.get("view/show_comment"))
        header_state = SETTINGS.load_geometry("columns")
        if header_state:
            self.list_view.restore_header_state(header_state)

    def _build_status_bar(self) -> None:
        bar = self.statusBar()

        # The two left-hand cells are live buttons, as they are in WinRAR.
        self.disk_button = self._status_button(
            "disk", "Сменить папку", self.cmd_change_folder
        )
        bar.addWidget(self.disk_button)
        self.key_button = self._status_button(
            "key", "Пароль по умолчанию не задан", self.cmd_password
        )
        bar.addWidget(self.key_button)

        self.selection_label = QLabel("")
        self.selection_label.setObjectName("StatusPane")
        self.selection_label.setMinimumWidth(280)
        bar.addWidget(self.selection_label, 1)

        self.total_label = QLabel("")
        self.total_label.setObjectName("StatusPane")
        self.total_label.setMinimumWidth(220)
        bar.addPermanentWidget(self.total_label)

        # How much room is left where the files are going.  An archive manager
        # is one of the few programs that routinely fills a disk, and finding
        # out at 94% of an extraction is the wrong moment.
        self.space_label = QLabel("")
        self.space_label.setObjectName("StatusPane")
        self.space_label.setMinimumWidth(96)
        bar.addPermanentWidget(self.space_label)

    def _status_button(self, icon: str, tip: str, slot: Callable) -> QToolButton:
        button = QToolButton()
        button.setObjectName("StatusButton")
        button.setIcon(icons.icon(icon))
        button.setProperty("iconName", icon)
        button.setIconSize(QSize(16, 16))
        button.setAutoRaise(True)
        button.setToolTip(tip)
        button.clicked.connect(slot)
        return button

    # ------------------------------------------------------------------
    # navigation
    # ------------------------------------------------------------------

    @property
    def in_archive(self) -> bool:
        return self.archive_path is not None

    def navigate_to(self, folder: str, select: str = "", record: bool = True) -> bool:
        """Show a folder on disk, leaving archive mode if we were in one.

        *select* names the row to put the cursor on once the listing is up:
        most usefully, the folder just stepped out of.  *record* is what Back
        and Forward turn off so that walking the history does not rewrite it.
        """
        folder = os.path.abspath(os.path.expanduser(folder))
        if not (os.path.isdir(folder) and os.access(folder, os.R_OK | os.X_OK)):
            return self._report_folder_problem(folder)

        if record and not self.in_archive and self.current_folder != folder:
            self._remember_cursor()
            self._back.append(self.current_folder)
            del self._back[:-_HISTORY_DEPTH]
            self._forward.clear()

        was_archive = self.in_archive
        self.archive_path = None
        self.archive_info = None
        self.archive_folder = ""
        self.password = None
        self._filter = None
        self.current_folder = folder
        SETTINGS.set("places/last_folder", folder)
        # The address bar's drop-down is this list; without pushing to it the
        # history only ever held extraction folders.
        SETTINGS.push_history(folder)

        self._populate_filesystem(select or self._selection_memory.get(folder, ""))
        self.setWindowTitle(f"{folder} - LinRAR")
        self.comment_pane.clear()
        # Rebuilding the tree collapses every branch the user opened, so it is
        # built once and then simply revealed down to the new folder.
        if was_archive or not self._tree_ready:
            self.tree.show_filesystem(folder)
            self._tree_ready = True
        else:
            self.tree.reveal(folder)
        self._update_path_combo(folder)
        self._update_actions()
        return True

    def go_back(self) -> None:
        """Return to the previous place, the way a file manager does."""
        self._step(self._back, self._forward)

    def go_forward(self) -> None:
        """Go forward again after stepping back."""
        self._step(self._forward, self._back)

    def _step(self, from_stack: list[str], to_stack: list[str]) -> None:
        """Move one place along the history, pushing where we were onto the other.

        Back and Forward are the same operation with the stacks swapped, and
        writing them separately is how they came to disagree: only one of them
        knew that an entry can be an *archive* as well as a folder, so
        stepping out of an archive and back again landed in the folder the
        archive lives in rather than inside it.
        """
        if not from_stack:
            return
        target = from_stack.pop()
        here = self.archive_path or self.current_folder
        self._remember_cursor()

        if os.path.isdir(target):
            moved = self.navigate_to(target, record=False)
        elif os.path.isfile(target):
            moved = self.open_archive(target, record=False)
        else:
            # It has been deleted or unmounted since; say so and stay put
            # rather than walking the user into an error dialog.
            self.statusBar().showMessage(f"{target} is no longer there", 5000)
            self._update_actions()
            return

        if moved:
            to_stack.append(here)
            del to_stack[:-_HISTORY_DEPTH]
        self._update_actions()

    def _remember_cursor(self) -> None:
        """Note which row is current, so coming back lands on it again."""
        if self.in_archive or not self.current_folder:
            return
        items = self.list_view.selected_items()
        name = items[0].name if items else ""
        if not name:
            index = self.list_view.currentIndex()
            item = self.model.item_at(index.row()) if index.isValid() else None
            name = item.name if item is not None and not item.is_parent else ""
        if name:
            self._selection_memory[self.current_folder] = name
            # Oldest first in a dict, so trimming the front bounds the map.
            while len(self._selection_memory) > _SELECTION_MEMORY:
                self._selection_memory.pop(next(iter(self._selection_memory)))

    def _report_folder_problem(self, folder: str) -> bool:
        """Explain why a folder would not open, and offer somewhere to go."""
        problem = diagnose.describe_folder(folder)
        nearest = diagnose.nearest_existing(folder)
        ProblemDialog.report(
            self,
            problem,
            {
                diagnose.ACTION_PARENT: (
                    f"Перейти к {os.path.basename(nearest) or nearest}",
                    lambda: self.navigate_to(nearest),
                ),
            },
        )
        return False

    def read_archive(
        self, path: str, password: Optional[str] = None, announce: bool = True
    ) -> Optional[tuple]:
        """Read an archive's listing without disturbing the window.

        Returns ``(backend, info, password, path)``; *path* may differ from
        the one asked for, because a later volume of a split set is answered
        with the volume that carries the index.  ``None`` means it could not
        be read, and the reason has already been put on screen.

        This is the half of opening an archive that every operation needs;
        :meth:`open_archive` adds the half that changes what is on screen, and
        extracting deliberately does not.
        """
        path = os.path.abspath(os.path.expanduser(path))
        facts = diagnose.inspect_path(path)
        if (
            not facts.exists
            or facts.kind != "file"
            or not facts.readable
            or facts.size == 0
        ):
            self.report_path(path)
            return None

        # A later part of a split archive holds no index, so using it directly
        # gives a misleading fragment.  When the first volume is right there,
        # work from that instead, with a note rather than an error.
        if facts.volume > 1 and facts.first_volume:
            if announce:
                self.statusBar().showMessage(
                    f"{os.path.basename(path)} — часть {facts.volume} из набора, "
                    f"поэтому открывается {os.path.basename(facts.first_volume)}",
                    8000,
                )
            path = facts.first_volume
            facts = diagnose.inspect_path(path)

        try:
            backend, fmt = REGISTRY.for_path(path)
        except OperationError as exc:
            self.report_path(path, exc)
            return None

        # A default password set for the session is tried before the user is
        # asked for one again, and so is every saved password whose mask fits
        # this archive: the point of saving one is not being asked.
        attempt_password = password if password is not None else self.password
        stored = _StoredPasswords(path) if password is None else _StoredPasswords()
        while True:
            try:
                info = self._busy(backend.read_info, path, attempt_password)
                break
            except PasswordRequired:
                nxt = stored.next_after(attempt_password)
                if nxt is not None:
                    attempt_password = nxt
                    continue
                result = PasswordDialog.ask(self, os.path.basename(path))
                if result is None:
                    return None
                attempt_password = result[0] or None
            except OperationError as exc:
                self.report_path(path, exc)
                return None

        if stored.used(attempt_password) and announce:
            self.statusBar().showMessage(
                f"{os.path.basename(path)} unlocked with a saved password", 6000
            )

        # A backend that returns nothing at all for a file whose contents say
        # it is not an archive has refused it, whatever its exit status said.
        # Showing an empty archive window instead is how "nothing happened"
        # gets mistaken for a bug in LinRAR.
        if not info.entries and facts.mislabelled:
            self.report_path(path)
            return None

        # The backend's own idea of the format usually wins, but 7-Zip calls a
        # .deb an "Ar" archive: true, and less useful than what the signature
        # already proved.
        if info.format is ArchiveFormat.UNKNOWN or (
            info.format is ArchiveFormat.AR and fmt is ArchiveFormat.DEB
        ):
            info.format = fmt
        return backend, info, attempt_password, path

    def open_archive(
        self, path: str, password: Optional[str] = None, record: bool = True
    ) -> bool:
        """Enter an archive, explaining clearly whenever that is not possible.

        Every way this can fail (a file that vanished, one that is not an
        archive at all, a volume opened out of order, a format whose tool is
        not installed, a damaged download) is diagnosed and reported with
        what LinRAR actually found, rather than passed through as the archive
        tool's own "cannot open".

        *record* is what Back and Forward turn off, exactly as in
        :meth:`navigate_to`: walking the history must not rewrite it.
        """
        path = os.path.abspath(os.path.expanduser(path))
        # Handed a folder (from the command line, a favourite, or the address
        # bar): browse it instead of complaining about it.
        if os.path.isdir(path):
            return self.navigate_to(path)

        result = self.read_archive(path, password)
        if result is None:
            return False
        _backend, info, attempt_password, path = result

        # Stepping into an archive is a navigation too: Back leaves it again.
        if record and not self.in_archive and self.current_folder:
            self._remember_cursor()
            self._back.append(self.current_folder)
            del self._back[:-_HISTORY_DEPTH]
            self._forward.clear()

        self.archive_path = path
        self.archive_info = info
        self.archive_folder = ""
        self.password = attempt_password
        self._filter = None

        self._populate_archive()
        self.setWindowTitle(f"{os.path.basename(path)} - LinRAR")
        self.comment_pane.setPlainText(info.comment)
        if info.comment and not self.comment_pane.isVisible():
            # WinRAR pops the comment pane open when an archive carries one.
            self._show_comment_pane(True)
            self.act_show_comment.setChecked(True)

        folders = sorted(
            {e.name for e in info.entries if e.is_dir}
            | {e.parent for e in info.entries if e.parent}
        )
        self.tree.show_archive(os.path.basename(path), [f for f in folders if f])
        SETTINGS.push_recent(path)
        self._rebuild_recent()
        self._update_path_combo(path)
        self._update_actions()
        self.key_button.setToolTip(
            "Для этого архива задан пароль" if attempt_password else "Пароль не задан"
        )
        return True

    def close_archive(self) -> None:
        if not self.in_archive:
            return
        archive = self.archive_path or ""
        folder = os.path.dirname(archive) or self.current_folder
        # Opening the archive pushed this folder onto the Back stack; leaving
        # it again by the front door means Back should not repeat the step.
        if self._back and self._back[-1] == folder:
            self._back.pop()
        # Leave the archive selected in the folder it lives in: it is what the
        # user was just looking at.
        self.navigate_to(folder, select=os.path.basename(archive))

    def go_up(self) -> None:
        if self.in_archive:
            if self.archive_folder:
                parent = (
                    self.archive_folder.rsplit("/", 1)[0]
                    if "/" in self.archive_folder
                    else ""
                )
                self.enter_archive_folder(parent)
            else:
                self.close_archive()
            return
        current = self.current_folder.rstrip("/")
        parent = os.path.dirname(current)
        if parent and parent != self.current_folder:
            # The folder just left is selected in its parent, so the cursor
            # follows the eye rather than jumping to the top of the list.
            self.navigate_to(parent, select=os.path.basename(current))
        else:
            self.statusBar().showMessage("Это верх файловой системы", 3000)

    def enter_archive_folder(self, folder: str, select: str = "") -> None:
        self.archive_folder = folder
        self._filter = None
        self._populate_archive(select)
        self.tree.select_archive_folder(folder)
        self._update_path_combo(self.archive_path or "")
        self._update_actions()

    def refresh(self) -> None:
        """Re-read what is on screen, and drop any find filter (F5)."""
        filtered = self._filter is not None
        self._filter = None
        if self.in_archive:
            path, password = self.archive_path, self.password
            folder, cursor = self.archive_folder, self._current_name()
            if path and self.open_archive(path, password):
                self.enter_archive_folder(folder, cursor)
        else:
            self._populate_filesystem(self._current_name())
            # A folder created or deleted elsewhere should show up in the tree
            # as well, not only in the listing.
            self.tree.reload(self.current_folder)
        if filtered:
            self.statusBar().showMessage("Фильтр сброшен", 3000)

    def _current_name(self) -> str:
        """The name of the row under the cursor, for restoring it after a reload."""
        items = self.list_view.selected_items()
        if items:
            return items[0].name
        index = self.list_view.currentIndex()
        item = self.model.item_at(index.row()) if index.isValid() else None
        return item.name if item is not None and not item.is_parent else ""

    # ------------------------------------------------------------------
    # listing
    # ------------------------------------------------------------------

    def _populate_filesystem(self, select: str = "") -> None:
        items: list[ListingItem] = []
        parent = os.path.dirname(self.current_folder.rstrip("/"))
        if parent and parent != self.current_folder:
            items.append(ListingItem(name="..", path=parent, is_dir=True, is_parent=True))

        show_hidden = SETTINGS.get("view/show_hidden")
        unreadable = None
        try:
            with os.scandir(self.current_folder) as entries:
                for entry in entries:
                    if not show_hidden and entry.name.startswith("."):
                        continue
                    try:
                        stat = entry.stat(follow_symlinks=False)
                        is_dir = entry.is_dir(follow_symlinks=True)
                        size = 0 if is_dir else stat.st_size
                        mtime = datetime.fromtimestamp(stat.st_mtime)
                    except OSError:
                        is_dir, size, mtime = False, 0, None
                    items.append(
                        ListingItem(
                            name=entry.name,
                            path=entry.path,
                            is_dir=is_dir,
                            size=size,
                            mtime=mtime,
                            is_link=entry.is_symlink(),
                        )
                    )
        except OSError as exc:
            unreadable = exc

        if self._filter:
            items = [i for i in items if i.is_parent or self._filter(i)]

        self.model.set_items(items, archive_mode=False)
        self.list_view.configure_columns(archive_mode=False)
        self._select_named(select)
        self._update_status()
        if unreadable is not None:
            # Reported after the (empty) listing is up, so the window still
            # shows where it is rather than the folder it failed to leave.
            self._report_folder_problem(self.current_folder)

    def _select_named(self, name: str) -> None:
        """Put the cursor on the row called *name*, and scroll it into view."""
        if not name:
            return
        for row, item in enumerate(self.model.items):
            if item.name != name or item.is_parent:
                continue
            index = self.model.index(row, 0)
            selection = self.list_view.selectionModel()
            selection.setCurrentIndex(
                index,
                selection.SelectionFlag.ClearAndSelect
                | selection.SelectionFlag.Rows,
            )
            view = self.list_view.view
            view.scrollTo(index, view.ScrollHint.PositionAtCenter)
            return

    def _populate_archive(self, select: str = "") -> None:
        info = self.archive_info
        if info is None:
            return

        items: list[ListingItem] = []
        items.append(
            ListingItem(name="..", path="", is_dir=True, is_parent=True)
        )

        folder = self.archive_folder
        seen_dirs: set[str] = set()

        for entry in info.entries:
            name = entry.name
            if folder:
                if not name.startswith(folder + "/"):
                    continue
                remainder = name[len(folder) + 1 :]
            else:
                remainder = name
            if not remainder:
                continue

            if "/" in remainder:
                # A deeper path implies a folder at this level.
                child = remainder.split("/", 1)[0]
                full = f"{folder}/{child}" if folder else child
                if full in seen_dirs:
                    continue
                seen_dirs.add(full)
                items.append(
                    ListingItem(name=child, path=full, is_dir=True, mtime=entry.mtime)
                )
                continue

            if entry.is_dir:
                if name in seen_dirs:
                    continue
                seen_dirs.add(name)
                items.append(
                    ListingItem(
                        name=remainder,
                        path=name,
                        is_dir=True,
                        mtime=entry.mtime,
                        entry=entry,
                    )
                )
                continue

            items.append(
                ListingItem(
                    name=remainder,
                    path=name,
                    is_dir=False,
                    size=entry.size,
                    packed=entry.packed_size,
                    mtime=entry.mtime,
                    crc=entry.crc,
                    encrypted=entry.encrypted,
                    is_link=entry.is_link,
                    entry=entry,
                )
            )

        if self._filter:
            items = [i for i in items if i.is_parent or self._filter(i)]

        self.model.set_items(items, archive_mode=True)
        self.list_view.configure_columns(archive_mode=True)
        self._select_named(select)
        self._update_status()

    def _update_path_combo(self, path: str) -> None:
        self.path_combo.blockSignals(True)
        self.path_combo.clear()
        if self.in_archive:
            display = path
            if self.archive_folder:
                display = f"{path}\\{self.archive_folder.replace('/', chr(92))}"
            self.path_combo.addItem(icons.icon("archive-small"), display)
        else:
            self.path_combo.addItem(icons.icon("folder"), path)
            for entry in SETTINGS.history():
                if entry != path and os.path.isdir(entry):
                    self.path_combo.addItem(icons.icon("folder"), entry)
        self.path_combo.setCurrentIndex(0)
        self.path_combo.blockSignals(False)

    def _update_status(self) -> None:
        selected = self.list_view.selected_items()
        if len(selected) == 1 and not selected[0].is_dir:
            # One file: name what it is, which is more use than counting to one.
            item = selected[0]
            self.selection_label.setText(
                f"{item.type_name}, {format_size(item.size)} байт"
            )
        elif selected:
            files = [i for i in selected if not i.is_dir]
            total = sum(i.size for i in files)
            self.selection_label.setText(
                f"Выбрано: {len(selected)}  "
                f"{format_size(total)} байт в {len(files)} файл(ах)"
            )
        else:
            self.selection_label.setText("")

        items = [i for i in self.model.items if not i.is_parent]
        files = [i for i in items if not i.is_dir]
        total = sum(i.size for i in files)
        folders = len(items) - len(files)
        self.total_label.setText(
            f"Всего {format_size(total)} байт в {len(files)} файл(ах)"
            + (f", {folders} папк(ах)" if folders else "")
        )
        self._update_free_space()

    def _update_free_space(self) -> None:
        """Room left on the filesystem the current folder lives on."""
        label = getattr(self, "space_label", None)
        if label is None:
            return
        where = (
            os.path.dirname(self.archive_path) if self.in_archive and self.archive_path
            else self.current_folder
        )
        try:
            usage = shutil.disk_usage(where or "/")
        except OSError:
            label.setText("")
            label.setToolTip("")
            return
        label.setText(f"Свободно {format_size_short(usage.free)}")
        percent = int(usage.used * 100 / usage.total) if usage.total else 0
        label.setToolTip(
            f"{where}\n"
            f"Свободно {format_size_short(usage.free)} из "
            f"{format_size_short(usage.total)} (занято {percent}%)"
        )

    def _update_actions(self) -> None:
        in_archive = self.in_archive
        writable = True
        if in_archive and self.archive_info is not None:
            writable = not self.archive_info.locked

        self.act_close.setEnabled(in_archive)
        self.act_test.setEnabled(in_archive)
        self.act_info.setEnabled(in_archive)
        self.act_comment.setEnabled(in_archive and writable)
        self.act_protect.setEnabled(in_archive and writable)
        self.act_sfx.setEnabled(in_archive and writable)
        self.act_lock.setEnabled(in_archive and writable)
        self.act_rename.setEnabled(in_archive and writable)
        self.act_extract_here.setEnabled(in_archive)
        self.act_save_as.setEnabled(in_archive)
        self.act_report.setEnabled(in_archive)
        self.act_recovery_volumes.setEnabled(in_archive)
        self.act_new_folder.setEnabled(not in_archive)
        self.act_cut.setEnabled(not in_archive)
        self.act_paste.setEnabled(not in_archive)

        # A greyed-out Back is the only honest way to say there is nowhere to
        # go back to; the tooltip names where each one leads.
        self.act_back.setEnabled(bool(self._back))
        self.act_forward.setEnabled(bool(self._forward))
        self.act_back.setToolTip(
            f"Назад к {self._back[-1]}" if self._back else "Некуда возвращаться"
        )
        self.act_forward.setToolTip(
            f"Вперёд к {self._forward[-1]}" if self._forward
            else "Некуда идти вперёд"
        )
        if in_archive:
            self.act_up.setEnabled(True)
            self.act_up.setToolTip(
                "Покинуть эту папку" if self.archive_folder else "Закрыть архив"
            )
        else:
            parent = os.path.dirname(self.current_folder.rstrip("/"))
            self.act_up.setEnabled(bool(parent) and parent != self.current_folder)
            self.act_up.setToolTip(f"На уровень выше: {parent}" if parent else "На уровень выше")
        self.list_view.setDragEnabled(True)

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------

    def _on_item_activated(self, item: ListingItem) -> None:
        if item.is_parent:
            self.go_up()
            return
        if self.in_archive:
            if item.is_dir:
                self.enter_archive_folder(item.path)
            else:
                self.cmd_view()
            return
        if item.is_dir:
            self.navigate_to(item.path)
        elif filetypes.is_document_container(item.name):
            # A .docx really is a ZIP archive, and LinRAR will open it as one
            # when asked -- but double-clicking a document asks for the word
            # processor, not for a listing of word/document.xml.  The right
            # click menu offers the other reading.
            self._open_externally(item.path)
        elif looks_like_archive(item.name) or detect_format(item.path) is not (
            ArchiveFormat.UNKNOWN
        ):
            self.open_archive(item.path)
        else:
            self._open_externally(item.path)

    def _on_tree_folder(self, path: str) -> None:
        if self.in_archive:
            self.enter_archive_folder(path)
        elif path and path != self.current_folder:
            self.navigate_to(path)

    def _on_path_entered(self) -> None:
        text = self.path_combo.currentText().strip()
        if not text:
            return
        # Typed by hand, so it may carry a ~, a $HOME, or a relative path
        # meant against the folder on screen.
        expanded = os.path.expandvars(os.path.expanduser(text))
        if not os.path.isabs(expanded):
            expanded = os.path.join(self.current_folder, expanded)
        expanded = os.path.normpath(expanded)
        if os.path.isdir(expanded):
            self.navigate_to(expanded)
        elif os.path.exists(expanded):
            self.open_archive(expanded)
        else:
            self._report_folder_problem(expanded)
            self._update_path_combo(self.archive_path or self.current_folder)

    def _on_path_activated(self, index: int) -> None:
        if self.in_archive:
            return
        text = self.path_combo.itemText(index)
        if os.path.isdir(text) and text != self.current_folder:
            self.navigate_to(text)

    def _show_context_menu(self, pos) -> None:
        menu = QMenu(self)
        selected = self.list_view.selected_items()

        if self.in_archive:
            menu.addAction(self.act_extract_to)
            menu.addAction(self.act_extract_here)
            menu.addAction(self.act_view)
            menu.addAction(self.act_save_as)
            menu.addSeparator()
            menu.addAction(self.act_copy)
            menu.addAction(self.act_test)
            menu.addAction(self.act_delete)
            menu.addAction(self.act_rename)
            menu.addSeparator()
            menu.addAction(self.act_checksums)
            menu.addAction(self.act_properties)
        else:
            if len(selected) == 1 and selected[0].is_dir:
                open_action = menu.addAction(icons.icon("folder"), "Open")
                open_action.triggered.connect(
                    lambda: self.navigate_to(selected[0].path)
                )
            elif len(selected) == 1 and filetypes.is_document_container(
                selected[0].name
            ):
                # Both readings of the same file, in the order they are wanted:
                # the document first, the ZIP it is stored in second.
                target = selected[0].path
                described = filetypes.by_name(selected[0].name).label
                external = menu.addAction(f"Открыть {described.lower()}")
                external.triggered.connect(lambda: self._open_externally(target))
                inspect = menu.addAction(icons.icon("view"), "Просмотр в LinRAR")
                inspect.triggered.connect(lambda: self._view_disk_file(target))
                as_archive = menu.addAction(
                    icons.icon("archive-small"), "Открыть как архив"
                )
                as_archive.triggered.connect(lambda: self.open_archive(target))
                menu.addAction(self.act_extract_to)
            elif len(selected) == 1 and looks_like_archive(selected[0].name):
                open_action = menu.addAction(icons.icon("archive-small"), "Открыть архив")
                open_action.triggered.connect(
                    lambda: self.open_archive(selected[0].path)
                )
                menu.addAction(self.act_extract_to)
            elif len(selected) == 1 and not selected[0].is_dir:
                # An ordinary file: the two things LinRAR can usefully do with
                # it, rather than a menu of commands that all refuse.
                target = selected[0].path
                external = menu.addAction("Открыть в другой программе")
                external.triggered.connect(
                    lambda: self._open_externally(target)
                )
                inspect = menu.addAction(icons.icon("view"), "Просмотр в LinRAR")
                inspect.triggered.connect(lambda: self._view_disk_file(target))
            menu.addSeparator()
            menu.addAction(self.act_add)
            menu.addAction(self.act_new_folder)
            menu.addSeparator()
            menu.addAction(self.act_copy)
            menu.addAction(self.act_cut)
            menu.addAction(self.act_paste)
            if selected:
                menu.addSeparator()
                menu.addAction(self.act_delete)
                menu.addAction(self.act_rename)
                if any(not item.is_dir for item in selected):
                    menu.addAction(self.act_checksums)
                menu.addAction(self.act_properties)
        menu.addSeparator()
        menu.addAction(self.act_copy_path)
        menu.addAction(self.act_select_all)
        if not self.in_archive:
            menu.addAction(self.act_back)
            menu.addAction(self.act_up)
        menu.addAction(self.act_refresh)
        menu.exec(self.list_view.viewport().mapToGlobal(pos))

    # -- drag and drop -----------------------------------------------------

    #: Above this, dragging a selection out of an archive is refused rather
    #: than freezing the window while gigabytes are unpacked to /tmp.  Extract
    #: is the command for that, and it has a progress window and a Cancel.
    DRAG_LIMIT = 512 * 1024 * 1024

    def _stage_members(self, members: list[str], prefix: str) -> Optional[str]:
        """Unpack *members* into a scratch folder and return where it is.

        The folder is registered for cleanup on exit, so nothing here has to
        remember to tidy up after itself.  ``None`` means it did not work, and
        the reason is already on the status bar.
        """
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None or not members:
            return None
        workdir = tempfile.mkdtemp(prefix=prefix)
        self._temp_dirs.append(workdir)
        options = ExtractOptions(
            destination=workdir,
            members=members,
            password=self.password,
            overwrite_mode=OverwriteMode.OVERWRITE,
        )
        try:
            self._busy(backend.extract, self.archive_path, options)
        except OperationError as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            if workdir in self._temp_dirs:
                self._temp_dirs.remove(workdir)
            self.statusBar().showMessage(
                f"Не удалось извлечь файлы: {exc.message}", 8000
            )
            return None
        return workdir

    def _selection_bytes(self, members: list[str]) -> int:
        """How much the named members unpack to."""
        if self.archive_info is None:
            return 0
        wanted = set(members)
        return sum(
            entry.size for entry in self.archive_info.entries
            if not entry.is_dir and entry.name in wanted
        )

    def _paths_for_drag(self, items: list[ListingItem]) -> list[str]:
        """Unpack the rows being dragged, and hand back where they landed.

        Qt asks for this at the *start* of the drag, before the pointer moves,
        so the work is done here and not on the drop; there is no drop to
        hook: the file manager on the other end does that part.
        """
        members = self._expand_selection(items)
        if not members:
            return []

        total = self._selection_bytes(members)
        if total > self.DRAG_LIMIT:
            self.statusBar().showMessage(
                f"{format_size(total)} байт слишком много для перетаскивания: "
                "используйте Извлекать вместо этого",
                8000,
            )
            return []

        workdir = self._stage_members(members, "linrar-drag-")
        if workdir is None:
            return []
        # Hand over the topmost thing each selected row produced, so dragging
        # a folder drops the folder rather than a scatter of loose files.
        roots = {member.split("/", 1)[0] for member in members}
        return [
            os.path.join(workdir, root)
            for root in sorted(roots)
            if os.path.exists(os.path.join(workdir, root))
        ]

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if not paths:
            return
        event.acceptProposedAction()

        if self.in_archive:
            # With an archive open, dropping files onto the window means
            # adding them to that archive.
            self._add_to_open_archive(paths)
            return
        if len(paths) == 1 and os.path.isdir(paths[0]):
            self.navigate_to(paths[0])
            return
        if len(paths) == 1 and detect_format(paths[0]) is not ArchiveFormat.UNKNOWN:
            self.open_archive(paths[0])
            return
        self.cmd_add(paths)

    def _add_to_open_archive(self, paths: list[str]) -> None:
        """Add files dropped onto the window to the archive that is open.

        Every backend already knows how to add into an existing archive
        (``rar a``, the ZIP backend merges with the entries it finds, ``7z a``
        appends), so all that was missing was the flow: dropping files onto
        an open archive used to open the create-a-new-archive dialog instead.
        """
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None or self.archive_info is None:
            return
        if self.archive_info.locked:
            self.statusBar().showMessage(
                f"{os.path.basename(self.archive_path)}: архив защищён от изменений",
                5000,
            )
            return
        paths = [p for p in paths if os.path.exists(p)]
        if not paths:
            return

        archive_path = self.archive_path
        fmt = self.archive_info.format
        # Store names relative to the folder that actually contains the
        # dropped items, the way cmd_add does for a picked selection.
        base = os.path.commonpath(
            [os.path.dirname(os.path.abspath(p)) or "/" for p in paths]
        )

        def make_work(password: Optional[str]):
            options = CompressOptions(
                archive_path=archive_path,
                format=fmt,
                update_mode=UpdateMode.ADD_REPLACE,
                base_folder=base,
            )
            # whatever password the archive is known by (remembered for the
            # session, or just entered for this operation)
            options.password = password

            def work(ctx: TaskContext):
                backend.create(paths, options, ctx)
                return archive_path

            return work

        plan = _size_plan(paths)
        ok, _result = self._run_with_password(
            make_work,
            f"Добавление в {os.path.basename(archive_path)}",
            sum(plan.values()),
            len(plan),
            plan=plan,
            archive_path=archive_path,
        )
        if ok:
            self.refresh()
            self.statusBar().showMessage(
                f"Добавлено в {os.path.basename(archive_path)}", 5000
            )

    # ------------------------------------------------------------------
    # task helper
    # ------------------------------------------------------------------

    def _run_task(
        self,
        work: Callable[[TaskContext], object],
        title: str,
        total_bytes: int = 0,
        total_items: int = 0,
        plan: Optional[dict] = None,
        ratio_path: str = "",
    ) -> tuple[Optional[bool], object, Optional[OperationError]]:
        """Run *work* with a modal progress window.

        *plan* maps each member to its size.  With it the overall bar is
        weighted by bytes, which is what makes it move at a different rate
        from the per-file bar above it; without it, all the operation can say
        is how many members it has started.

        Returns ``(ok, result, error)``.  ``ok`` is ``None`` when the user sent
        the operation to the background: the task then finishes on its own and
        reports through the status bar, so callers should simply return.
        """
        task = Task(work, title, self)
        task.ctx.total_items = total_items
        if plan:
            # Only with real sizes: a byte total with no per-member sizes
            # would leave the overall bar pinned at zero.
            task.ctx.plan(plan, total_bytes)
        self._task = task
        dialog = ProgressDialog(self, task, title, total_bytes)
        if ratio_path:
            dialog.watch_ratio(ratio_path)
        dialog.exec()
        if dialog.backgrounded and task.isRunning():
            self._adopt_background_task(task, title)
            return None, None, None
        if not task.wait(5000):
            # The worker outlived the window: a child process that ignored the
            # cancel, or a very long final flush.  Reporting success here (as
            # this used to) claims an operation finished while it is still
            # running, so it is adopted and reported when it really ends.
            self._adopt_background_task(task, title)
            return None, None, None
        self._task = None
        if task.error is not None:
            return False, None, task.error
        return True, task.result, None

    def _adopt_background_task(self, task: Task, title: str) -> None:
        """Keep a backgrounded task alive and report its completion later."""
        self._task = None
        self._background_tasks.append(task)
        task.succeeded.connect(
            lambda _r, t=task, s=title: self._background_finished(t, s, None)
        )
        task.failed.connect(
            lambda err, t=task, s=title: self._background_finished(t, s, err)
        )
        task.passwordNeeded.connect(
            lambda err, t=task, s=title: self._background_finished(t, s, err)
        )
        self.statusBar().showMessage(f"{title}: continuing in the background")

    def _background_finished(
        self, task: Task, title: str, error: Optional[OperationError]
    ) -> None:
        if task in self._background_tasks:
            self._background_tasks.remove(task)
        if error is None:
            self.statusBar().showMessage(f"{title}: finished", 8000)
            self.refresh()
        elif "cancelled" in getattr(error, "message", "").lower():
            self.statusBar().showMessage(f"{title}: cancelled", 6000)
        else:
            QMessageBox.critical(
                self, "LinRAR", f"{title} failed.\n\n{error.message}"
            )

    def _run_with_password(
        self,
        make_work: Callable[[Optional[str]], Callable[[TaskContext], object]],
        title: str,
        total_bytes: int = 0,
        total_items: int = 0,
        plan: Optional[dict] = None,
        archive_path: str = "",
    ) -> tuple[bool, object]:
        """Run an archive operation, prompting for a password as needed.

        ``make_work`` receives the password to use and returns the worker.  A
        wrong or missing password loops back to the prompt instead of failing,
        and the accepted password is remembered for the rest of the session.
        Saved passwords whose mask fits the archive are tried first, so an
        archive the user has already told LinRAR about never asks again.
        *archive_path* names the archive being worked on; it defaults to the
        open one, and callers that work on an archive **without** opening it
        (Extract Here and Test from the file list, and the right-click menu)
        must pass it, or the saved passwords would not be found.
        """
        subject = archive_path or self.archive_path or ""
        stored = _StoredPasswords(subject)
        while True:
            ok, result, error = self._run_task(
                make_work(self.password), title, total_bytes, total_items, plan
            )
            if ok:
                return True, result
            if ok is None or error is None:
                return False, None
            if isinstance(error, PasswordRequired):
                nxt = stored.next_after(self.password)
                if nxt is not None:
                    self.password = nxt
                    continue
                answer = PasswordDialog.ask(self, os.path.basename(subject))
                if answer is None:
                    return False, None
                self.password = answer[0] or None
                continue
            self._report(error)
            return False, None

    def _report(self, error: OperationError, title: str = "LinRAR") -> None:
        if "cancelled" in error.message.lower():
            self.statusBar().showMessage("Операция отменена", 4000)
            return
        QMessageBox.critical(self, title, error.message)

    # -- explaining a file that would not open ----------------------------

    def _busy(self, work: Callable, *args):
        """Run a short blocking call with the wait cursor showing.

        Listing an archive happens before there is a progress window to put it
        in, and on a large one it is long enough to look like a freeze.
        """
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return work(*args)
        finally:
            QApplication.restoreOverrideCursor()

    def report_path(
        self, path: str, error: Optional[BaseException] = None
    ) -> None:
        """Diagnose *path* and show what was found, with what to do about it."""
        problem = diagnose.describe(path, error)
        ProblemDialog.report(self, problem, self._problem_actions(path))

    def _problem_actions(self, path: str) -> dict:
        """Every action a problem may offer, wired to this window.

        The dialog only shows the ones the problem itself asked for, so this
        one table can be handed to every caller.
        """
        nearest = diagnose.nearest_existing(os.path.dirname(path) or path)
        volume = first_volume(path)
        return {
            diagnose.ACTION_DEPENDENCIES: (
                "Установить инструменты...", self.cmd_dependencies,
            ),
            diagnose.ACTION_FIRST_VOLUME: (
                f"Open {os.path.basename(volume)}" if volume else "Открыть том 1",
                lambda: volume and self.open_archive(volume),
            ),
            diagnose.ACTION_OPEN_EXTERNAL: (
                "Открыть в другой программе", lambda: self._open_externally(path),
            ),
            diagnose.ACTION_VIEW: (
                "Просмотр в LinRAR", lambda: self._view_disk_file(path),
            ),
            diagnose.ACTION_REPAIR: (
                "Восстановить...", lambda: self.cmd_repair(path),
            ),
            diagnose.ACTION_PARENT: (
                f"Перейти к {os.path.basename(nearest) or nearest}",
                lambda: self.navigate_to(nearest),
            ),
            diagnose.ACTION_RETRY: ("Refresh", self.refresh),
        }

    def _open_externally(self, path: str) -> bool:
        """Hand a file to the desktop, and say so when nothing takes it."""
        if QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            self.statusBar().showMessage(
                f"Opened {os.path.basename(path)} in another application", 4000
            )
            return True
        # openUrl reports only that the handover failed, so the reason has to
        # be worked out here rather than guessed at by the user.
        problem = diagnose.describe_no_handler(path)
        ProblemDialog.report(
            self,
            problem,
            {
                diagnose.ACTION_VIEW: (
                    "Просмотр в LinRAR", lambda: self._view_disk_file(path),
                ),
            },
        )
        return False

    def _view_disk_file(self, path: str, limit: int = 32 * 1024 * 1024) -> None:
        """Show a file from disk in LinRAR's own viewer."""
        try:
            with open(path, "rb") as handle:
                data = handle.read(limit)
        except OSError as exc:
            self.report_path(path, OperationError(str(exc)))
            return
        viewer = ViewerDialog(self, os.path.basename(path), data, path)
        viewer.exec()
        if viewer.open_as_archive:
            self.open_archive(path)

    def _backend_for_open_archive(self):
        if self.archive_path is None:
            return None
        try:
            backend, _fmt = REGISTRY.for_path(self.archive_path)
        except OperationError as exc:
            QMessageBox.warning(self, "LinRAR", exc.message)
            return None
        return backend

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------

    def cmd_add(self, paths: Optional[list[str]] = None) -> None:
        """Add files to a new or existing archive."""
        if isinstance(paths, bool) or paths is None:
            if self.in_archive:
                QMessageBox.information(
                    self,
                    "LinRAR",
                    "Сначала закройте архив, затем выберите файлы, которые "
                    "нужно добавить.",
                )
                return
            selected = self.list_view.selected_items()
            paths = [i.path for i in selected]
            if not paths:
                paths, _f = QFileDialog.getOpenFileNames(
                    self, "Выберите файлы для добавления", self.current_folder
                )
            if not paths:
                return

        # Store paths relative to the folder that actually contains the
        # selection; the browser folder is wrong for files picked elsewhere
        # (wizard, drag and drop).
        base = os.path.commonpath(
            [os.path.dirname(os.path.abspath(p)) or "/" for p in paths]
        ) if paths else self.current_folder

        if len(paths) == 1:
            name = os.path.basename(paths[0].rstrip("/"))
            # Keep dotted folder names intact; only strip a file's extension.
            stem = os.path.splitext(name)[0] if os.path.isfile(paths[0]) else name
        else:
            stem = os.path.basename(base.rstrip("/")) or "archive"
        default_name = os.path.join(self.current_folder, f"{stem}.rar")

        dialog = ArchiveDialog(
            self, files=paths, base_folder=base, default_name=default_name
        )
        # A profile chosen from Options > Compression profiles pre-fills the
        # dialog; otherwise a default the user actually configured does.  The
        # untouched built-in "Default" deliberately does not, or it would undo
        # the settings the dialog just restored from the last archive made.
        profile = self._pending_profile or PROFILES.chosen_default()
        if profile is not None:
            dialog.apply_profile(profile)
        self._pending_profile = None
        if dialog.exec() != ArchiveDialog.DialogCode.Accepted:
            return

        options = dialog.options()
        files = dialog.selected_files()
        try:
            backend = REGISTRY.for_format(options.format)
        except OperationError as exc:
            QMessageBox.warning(self, "LinRAR", exc.message)
            return

        plan = _size_plan(files)
        total = sum(plan.values())
        if options.sfx_format == sfx.APPIMAGE:
            self._create_appimage(
                backend, files, options, dialog.sfx_options(), plan
            )
            return

        def work(ctx: TaskContext):
            backend.create(files, options, ctx)
            return options.archive_path

        ok, _result, error = self._run_task(
            work,
            f"Creating {os.path.basename(options.archive_path)}",
            total,
            len(plan),
            plan=plan,
            ratio_path=options.archive_path,
        )
        if not ok:
            if error is not None:
                self._report(error)
            return
        if not self.in_archive:
            self._populate_filesystem(os.path.basename(options.archive_path))
        # The backend may have adjusted the name (SFX archives become .sfx).
        self.statusBar().showMessage(
            f"Создан {os.path.basename(options.archive_path)}", 5000
        )

    def _create_appimage(
        self,
        backend,
        files: list[str],
        options: CompressOptions,
        sfx_options,
        plan: Optional[dict] = None,
    ) -> None:
        """Compress, then wrap the result into a self-extracting AppImage.

        An AppImage carries a whole RAR archive inside it, so the archive is
        built first: into a scratch folder, because the user asked for one
        file and should not be left tidying up an intermediate one.
        """
        target = options.archive_path
        if not self._confirm_appimage_runtime():
            return
        if plan is None:
            plan = _size_plan(files)

        staging = tempfile.mkdtemp(prefix="linrar-appimage-")
        self._temp_dirs.append(staging)
        stem = os.path.splitext(os.path.basename(target))[0] or "archive"
        options.archive_path = os.path.join(staging, f"{stem}.rar")
        options.create_sfx = False
        options.volume_size = 0

        def work(ctx: TaskContext):
            backend.create(files, options, ctx)
            ctx.on_message("Сборка самораспаковывающегося AppImage...")
            # build_sfx_appimage restarts the bars for its own phase.
            return sfx.build_sfx_appimage(
                options.archive_path, target, sfx_options, ctx,
                allow_download=True,
            )

        ok, result, error = self._run_task(
            work,
            f"Creating {os.path.basename(target)}",
            sum(plan.values()),
            len(plan),
            plan=plan,
        )
        shutil.rmtree(staging, ignore_errors=True)
        if staging in self._temp_dirs:
            self._temp_dirs.remove(staging)
        if not ok:
            if error is not None:
                self._report(error)
            return
        if not self.in_archive:
            self._populate_filesystem(os.path.basename(str(result or target)))
        self._appimage_created(str(result or target))

    def _confirm_appimage_runtime(self) -> bool:
        """Ask about the one-off runtime download, on the GUI thread.

        The worker cannot put a question on screen, so the answer has to be in
        hand before the task starts.
        """
        if os.path.isfile(sfx.cached_runtime_path()) or sfx.find_donor_appimage():
            return True
        url = sfx.RUNTIME_URL.format(arch=sfx.runtime_arch())
        reply = QMessageBox.question(
            self,
            "Среда AppImage",
            "LinRAR нужна среда AppImage (около 1 МБ) для сборки "
            "самораспаковывающегося архива, и её копия не найдена на "
            f"этой машине.\n\nСкачайте её один раз отсюда:\n{url}\n\n"
            "Она будет сохранена в кэше для будущего использования.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Yes:
            return True
        QMessageBox.information(
            self,
            "LinRAR",
            "Без среды AppImage нельзя собрать.\n\n"
            "Выберите вместо этого RAR .sfx; ему не нужны дополнительные файлы.",
        )
        return False

    def _appimage_created(self, path: str) -> None:
        QMessageBox.information(
            self,
            "LinRAR",
            f"Самораспаковывающийся AppImage создан:\n{path}\n\n"
            "Запустите его для извлечения, или из терминала:\n"
            f"    {os.path.basename(path)} --help",
        )

    def cmd_extract_to(self) -> None:
        if not self.in_archive:
            self._extract_selection(ask_options=True)
            return
        self._extract(ask_options=True)

    def cmd_extract_here(self) -> None:
        if not self.in_archive:
            self._extract_selection(ask_options=False)
            return
        self._extract(ask_options=False)

    def _extract_selection(self, ask_options: bool) -> None:
        """Extract whatever archives are selected in the folder listing."""
        selected = [i for i in self.list_view.selected_items() if not i.is_dir]
        archives = [
            i.path for i in selected
            if detect_format(i.path) is not ArchiveFormat.UNKNOWN
        ]
        if not archives:
            if len(selected) == 1:
                # Selected exactly one thing and it is not an archive: say why
                # rather than repeating "select an archive".
                self.report_path(selected[0].path)
                return
            QMessageBox.information(
                self, "LinRAR", "Выберите один или несколько архивов, или сначала откройте один."
            )
            return
        self.extract_paths(archives, ask_options)

    # -- entry points for the file manager's right-click menu --------------

    def extract_paths(
        self, paths: list[str], ask_options: bool, into_folder: bool = False
    ) -> None:
        """Unpack each archive in *paths*, one after the other.

        The window is left exactly as it was.  WinRAR's *Extract here* never
        navigates anywhere, it puts a progress box on screen and gets on with
        it, and opening each archive in the browser first was both slower and
        a surprise, since it left the user somewhere they did not ask to be.

        With *into_folder*, each archive lands in a folder of its own named
        after the archive, next to it, instead of loose in the current one.
        """
        done = 0
        for path in paths:
            destination = None
            if into_folder:
                stem = _archive_stem(path)
                destination = os.path.join(
                    os.path.dirname(os.path.abspath(path)), stem
                )
            if self.extract_archive(path, ask_options, destination=destination):
                done += 1
        if paths and not self.in_archive:
            # New files may have appeared in the folder on screen.
            self._populate_filesystem(self._current_name())
        if done and len(paths) > 1:
            self.statusBar().showMessage(
                f"Извлечено {done} из {len(paths)} архивов", 6000
            )

    def extract_archive(
        self, path: str, ask_options: bool, destination: Optional[str] = None
    ) -> bool:
        """Extract one whole archive without opening it in the window."""
        result = self.read_archive(path)
        if result is None:
            return False
        backend, info, password, path = result
        return self._extract_from(
            backend, info, path, password, [], ask_options,
            destination=destination,
        )

    def test_paths(self, paths: list[str]) -> None:
        """Check each archive, again without opening any of them."""
        for path in paths:
            result = self.read_archive(path)
            if result is None:
                continue
            backend, info, password, path = result
            self._test_archive(backend, info, path, password)

    def _extract(self, ask_options: bool) -> None:
        """Extract from the archive open in the window, honouring the selection."""
        info = self.archive_info
        backend = self._backend_for_open_archive()
        if info is None or backend is None or self.archive_path is None:
            return
        members = self._expand_selection(self.list_view.selected_items())
        self._extract_from(
            backend, info, self.archive_path, self.password, members, ask_options
        )

    def _extract_from(
        self,
        backend,
        info: ArchiveInfo,
        archive_path: str,
        password: Optional[str],
        members: list[str],
        ask_options: bool,
        destination: Optional[str] = None,
    ) -> bool:
        """The one extraction path, whether or not the archive is on screen."""
        default_dir = destination or os.path.dirname(archive_path)

        if ask_options:
            dialog = ExtractDialog(
                self,
                archive_name=archive_path,
                destination=SETTINGS.get("places/extract_folder") or default_dir,
                members=members,
                password=password,
            )
            if dialog.exec() != ExtractDialog.DialogCode.Accepted:
                return False
            options = dialog.options()
            if dialog.extract_to_subfolders:
                stem = _archive_stem(archive_path)
                options.destination = os.path.join(options.destination, stem)
        else:
            options = ExtractOptions(
                destination=default_dir,
                members=members,
                password=password,
                overwrite_mode=OverwriteMode.ASK,
            )

        if options.password is not None:
            self.password = options.password

        resolved = self._resolve_overwrites(info, options)
        if resolved is None:
            return False
        options = resolved

        # A destination the user cannot write is not a dead end: offer to
        # finish the job with administrator rights instead.
        deploy = self._prepare_destination(options)
        if deploy is False:
            return False

        plan = _member_plan(info, options.members)
        total = sum(plan.values())

        def make_work(password_attempt: Optional[str]):
            options.password = password_attempt

            def work(ctx: TaskContext):
                backend.extract(archive_path, options, ctx)
                return options.destination

            return work

        ok, _destination = self._run_with_password(
            make_work,
            f"Извлечение из {os.path.basename(archive_path)}",
            total,
            len(plan),
            plan=plan,
            archive_path=archive_path,
        )
        if not ok:
            return False

        final = options.destination
        if deploy is not None:
            if not self._deploy_elevated(deploy, options.overwrite_mode):
                return False
            final = deploy[1]

        self.statusBar().showMessage(f"Извлечён в {final}", 6000)
        if options.open_when_done:
            QDesktopServices.openUrl(QUrl.fromLocalFile(final))
        return True

    # -- writing where the user cannot ------------------------------------

    def _prepare_destination(self, options: ExtractOptions):
        """Check the destination is writable; offer elevation when it is not.

        Returns ``None`` when nothing special is needed, ``False`` when the
        user backed out, or a ``(staging, destination)`` pair when the files
        are to be extracted aside and then moved into place as root.
        """
        destination = os.path.abspath(options.destination)
        probe = destination
        while probe and not os.path.exists(probe):
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            probe = parent
        if os.access(probe, os.W_OK):
            return None

        if elevation.is_root():
            return None
        if not elevation.available():
            QMessageBox.warning(
                self,
                "LinRAR",
                f"У вас нет прав на запись в:\n{destination}\n\n"
                "Не найден и способ получить права администратора: "
                "(pkexec, sudo и doas отсутствуют).",
            )
            return False

        reply = QMessageBox.question(
            self,
            "Требуется доступ администратора",
            f"{destination}\n\nне может быть записано от имени {getpass.getuser()}.\n\n"
            "Извлечь с правами администратора?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        if not self._request_elevation("Извлечение в защищённую папку"):
            return False

        staging = tempfile.mkdtemp(prefix="linrar-elevated-")
        self._temp_dirs.append(staging)
        options.destination = staging
        return staging, destination

    def _request_elevation(self, reason: str) -> bool:
        """Get administrator rights, asking for a password only if needed."""
        preference = str(SETTINGS.get("admin/method") or "auto")
        session = elevation.SESSION
        if elevation.is_root() or session.active:
            return True
        password = None
        if session.needs_password(preference):
            method = session.preferred(preference)
            password, ok = QInputDialog.getText(
                self,
                "Доступ администратора",
                f"{reason}.\n\nВведите свой пароль для "
                f"{method.binary if method else 'sudo'}:",
                QLineEdit.EchoMode.Password,
            )
            if not ok:
                return False
        granted, message = session.authenticate(password, preference)
        if not granted:
            QMessageBox.warning(self, "Доступ администратора", message)
        return granted

    def _deploy_elevated(self, deploy: tuple[str, str], mode: OverwriteMode) -> bool:
        """Copy the staged extraction into its real home, as root."""
        staging, destination = deploy
        flags = "-a"
        if mode is OverwriteMode.SKIP:
            flags += "n"  # --no-clobber: honour "skip existing files"
        script = (
            f"mkdir -p {shlex.quote(destination)} && "
            f"cp {flags} {shlex.quote(staging)}/. {shlex.quote(destination)}/"
        )
        code, output = elevation.SESSION.run(
            ["sh", "-c", script],
            str(SETTINGS.get("admin/method") or "auto"),
            timeout=1800,
        )
        shutil.rmtree(staging, ignore_errors=True)
        if code != 0:
            QMessageBox.critical(
                self,
                "LinRAR",
                "Файлы были распакованы, но их не удалось переместить в "
                f"{destination}.\n\n{output.strip()[-400:]}",
            )
            return False
        return True

    def _resolve_overwrites(
        self, info: ArchiveInfo, options: ExtractOptions
    ) -> Optional[ExtractOptions]:
        """Apply "Ask before overwrite" by prompting before the work starts."""
        if options.overwrite_mode is not OverwriteMode.ASK:
            return options

        wanted = set(options.members) if options.members else None
        conflicts: list[tuple[str, str, int, Optional[datetime]]] = []
        for entry in info.entries:
            if entry.is_dir:
                continue
            if wanted is not None and entry.name not in wanted:
                continue
            relative = (
                os.path.basename(entry.name) if options.no_paths else entry.name
            )
            target = os.path.join(options.destination, relative)
            if os.path.exists(target):
                conflicts.append((entry.name, target, entry.size, entry.mtime))

        if not conflicts:
            options.overwrite_mode = OverwriteMode.OVERWRITE
            return options

        outcome = resolve_conflicts(self, conflicts)
        if outcome is None:
            return None
        skip, rename = outcome

        if rename:
            options.overwrite_mode = OverwriteMode.RENAME
            return options

        options.overwrite_mode = OverwriteMode.OVERWRITE
        if skip:
            if wanted is None:
                wanted = {e.name for e in info.entries if not e.is_dir}
            options.members = sorted(wanted - set(skip))
            if not options.members:
                self.statusBar().showMessage("Нечего распаковывать", 4000)
                return None
        return options

    def _expand_selection(self, selected: list[ListingItem]) -> list[str]:
        """Turn selected rows into concrete archive member names.

        Selecting a folder must pull in everything beneath it, and selecting
        nothing means "the whole archive".

        One pass over the archive whatever the selection is.  Testing every
        entry against every selected folder, which is what this used to do,
        meant selecting a hundred folders in an archive of a hundred thousand
        members did ten million string comparisons before the progress window
        could even open.
        """
        if not selected or self.archive_info is None:
            return []
        members: set[str] = {item.path for item in selected}
        prefixes = tuple(
            item.path.rstrip("/") + "/" for item in selected if item.is_dir
        )
        if prefixes:
            for entry in self.archive_info.entries:
                if entry.name.startswith(prefixes):
                    members.add(entry.name)
        return sorted(members)

    def cmd_test(self) -> None:
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None or self.archive_info is None:
            return
        self._test_archive(
            backend, self.archive_info, self.archive_path, self.password
        )

    def _test_archive(
        self,
        backend,
        info: ArchiveInfo,
        archive_path: str,
        password: Optional[str],
    ) -> bool:
        def make_work(password_attempt: Optional[str]):
            def work(ctx: TaskContext):
                backend.test(archive_path, password_attempt, ctx)
                return True

            return work

        plan = _member_plan(info, [])
        ok, _result = self._run_with_password(
            make_work,
            f"Testing {os.path.basename(archive_path)}",
            sum(plan.values()),
            len(plan),
            plan=plan,
            archive_path=archive_path,
        )
        if ok:
            QMessageBox.information(
                self,
                "LinRAR",
                f"{os.path.basename(archive_path)}\n\n"
                f"Все {len(plan)} файл(ов) успешно проверены. Ошибок не найдено.",
            )
        return ok

    def cmd_view(self) -> None:
        selected = [i for i in self.list_view.selected_items() if not i.is_dir]
        if not selected:
            QMessageBox.information(self, "LinRAR", "Выберите файл для просмотра.")
            return
        item = selected[0]

        if not self.in_archive:
            # View means LinRAR's own viewer, on disk as well as in an archive;
            # double-clicking is what hands a file to the desktop.
            self._view_disk_file(item.path)
            return

        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None:
            return

        workdir = tempfile.mkdtemp(prefix="linrar-view-")
        self._temp_dirs.append(workdir)
        options = ExtractOptions(
            destination=workdir,
            members=[item.path],
            overwrite_mode=OverwriteMode.OVERWRITE,
        )
        archive_path = self.archive_path

        def make_work(password: Optional[str]):
            options.password = password

            def work(ctx: TaskContext):
                backend.extract(archive_path, options, ctx)
                return True

            return work

        ok, _result = self._run_with_password(
            make_work, f"Extracting {item.name}", item.size
        )
        if not ok:
            return

        extracted = os.path.join(workdir, item.path)
        if not os.path.isfile(extracted):
            for root, _dirs, names in os.walk(workdir):
                if item.name in names:
                    extracted = os.path.join(root, item.name)
                    break
        if not os.path.isfile(extracted):
            QMessageBox.warning(self, "LinRAR", "Не удалось извлечь файл.")
            return

        try:
            with open(extracted, "rb") as handle:
                data = handle.read(4 * 1024 * 1024)
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось прочитать файл.\n\n{exc}")
            return

        # The extracted copy goes with it: that is what lets the viewer hand
        # the member to the application that owns it, or open a nested archive.
        viewer = ViewerDialog(self, item.name, data, extracted)
        viewer.exec()
        if viewer.open_as_archive:
            self.open_archive(extracted)

    def cmd_delete(self) -> None:
        selected = self.list_view.selected_items()
        if not selected:
            return

        if self.in_archive:
            backend = self._backend_for_open_archive()
            if backend is None or self.archive_path is None:
                return
            members = self._expand_selection(selected)
            names = ", ".join(i.name for i in selected[:3])
            more = f" и ещё {len(selected) - 3}" if len(selected) > 3 else ""
            reply = QMessageBox.question(
                self,
                "Удаление",
                f"Удалить {names}{more} из архива?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            archive_path = self.archive_path

            def make_work(password: Optional[str]):
                def work(ctx: TaskContext):
                    backend.delete_members(archive_path, members, password, ctx)
                    return True

                return work

            ok, _r = self._run_with_password(make_work, "Удаление файлов")
            if ok:
                self.refresh()
            return

        names = ", ".join(i.name for i in selected[:3])
        more = f" и ещё {len(selected) - 3}" if len(selected) > 3 else ""
        reply = QMessageBox.question(
            self,
            "Удаление",
            f"Безвозвратно удалить {names}{more}?\n\nЭто нельзя отменить.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        errors = []
        for item in selected:
            try:
                if item.is_dir and not item.is_link:
                    shutil.rmtree(item.path)
                else:
                    os.unlink(item.path)
            except OSError as exc:
                errors.append(f"{item.name}: {exc}")
        if errors:
            QMessageBox.warning(
                self, "LinRAR", "Некоторые объекты не удалось удалить:\n\n" + "\n".join(errors)
            )
        self._populate_filesystem()
        if any(i.is_dir for i in selected):
            self.tree.reload(self.current_folder)

    def cmd_rename(self) -> None:
        selected = self.list_view.selected_items()
        if len(selected) != 1:
            QMessageBox.information(self, "LinRAR", "Выберите один объект для переименования.")
            return
        item = selected[0]
        new_name, ok = QInputDialog.getText(
            self, "Rename", "Новое имя:", text=item.name
        )
        if not ok or not new_name.strip() or new_name == item.name:
            return
        new_name = new_name.strip()

        if self.in_archive:
            backend = self._backend_for_open_archive()
            if backend is None or self.archive_path is None:
                return
            parent = item.path.rsplit("/", 1)[0] if "/" in item.path else ""
            target = f"{parent}/{new_name}" if parent else new_name

            # Renaming a folder must also rename everything beneath it, or the
            # children stay stranded under the old name.
            pairs = [(item.path, target)]
            if item.is_dir and self.archive_info is not None:
                prefix = item.path.rstrip("/") + "/"
                for entry in self.archive_info.entries:
                    if entry.name.startswith(prefix):
                        pairs.append(
                            (entry.name, target + "/" + entry.name[len(prefix):])
                        )
            archive_path = self.archive_path

            def make_work(password: Optional[str]):
                def work(ctx: TaskContext):
                    backend.rename_members(archive_path, pairs, password, ctx)
                    return True

                return work

            ok2, _r = self._run_with_password(make_work, "Renaming")
            if ok2:
                self.refresh()
            return

        target = os.path.join(os.path.dirname(item.path), new_name)
        if os.path.exists(target):
            QMessageBox.warning(self, "LinRAR", "Файл с таким именем уже существует.")
            return
        try:
            os.rename(item.path, target)
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось переименовать.\n\n{exc}")
            return
        self._populate_filesystem(new_name)
        if item.is_dir:
            self.tree.reload(self.current_folder)

    def cmd_find(self) -> None:
        dialog = FindDialog(self, self.in_archive)
        if dialog.exec() != FindDialog.DialogCode.Accepted:
            return
        query = dialog.query()
        if query.wants_text:
            self._find_text(query)
            return

        mask, case_sensitive = query.mask, query.case_sensitive

        def matches(item: ListingItem) -> bool:
            name = item.name if case_sensitive else item.name.lower()
            pattern = mask if case_sensitive else mask.lower()
            return fnmatch.fnmatch(name, pattern)

        self._filter = matches
        if self.in_archive:
            self._populate_archive()
        else:
            self._populate_filesystem()
        count = len([i for i in self.model.items if not i.is_parent])
        self.statusBar().showMessage(
            f"{count} item(s) match '{mask}': press F5 to clear the filter", 8000
        )

    def _find_text(self, query) -> None:
        """Search inside the files, rather than filtering the list by name.

        Reading files takes long enough to need the progress window and a way
        out of it, so it goes through the same task machinery every other slow
        operation uses.
        """
        from ..core import search as search_module
        from .dialogs.search import SearchResultsDialog, result_summary

        if self.in_archive:
            info, backend = self.archive_info, self._backend_for_open_archive()
            if info is None or backend is None or self.archive_path is None:
                return
            archive_path, password = self.archive_path, self.password
            where = os.path.basename(archive_path)

            def work(ctx: TaskContext):
                return search_module.search_archive(
                    archive_path, backend, info, query, password, ctx
                )
        else:
            folder = self.current_folder
            where = os.path.basename(folder) or folder

            def work(ctx: TaskContext):
                return search_module.search_folder(folder, query, ctx)

        ok, result, error = self._run_task(work, f"Searching {where}")
        if not ok:
            if error is not None:
                self._report(error)
            return
        if result is None:
            return

        window = SearchResultsDialog(
            self, query, result, where, in_archive=self.in_archive
        )
        window.goTo.connect(self._go_to_result)
        window.exec()
        self.statusBar().showMessage(result_summary(result, query), 10000)

    def _go_to_result(self, name: str) -> None:
        """Show a file the search found, wherever the window happens to be."""
        if self.in_archive:
            folder = name.rsplit("/", 1)[0] if "/" in name else ""
            self.enter_archive_folder(folder, name.rsplit("/", 1)[-1])
            return
        target = os.path.join(self.current_folder, name)
        parent = os.path.dirname(target)
        if parent and parent != self.current_folder and os.path.isdir(parent):
            self.navigate_to(parent, select=os.path.basename(target))
        else:
            self._select_named(os.path.basename(target))

    def cmd_info(self) -> None:
        if self.archive_info is None:
            return
        InfoDialog(self, self.archive_info).exec()

    def cmd_comment(self) -> None:
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None or self.archive_info is None:
            return
        dialog = CommentDialog(
            self, self.archive_path, self.archive_info.comment
        )
        if dialog.exec() != CommentDialog.DialogCode.Accepted:
            return
        comment = dialog.comment
        archive_path = self.archive_path

        def make_work(password: Optional[str]):
            def work(ctx: TaskContext):
                backend.set_comment(archive_path, comment, password, ctx)
                return True

            return work

        ok, _r = self._run_with_password(make_work, "Обновление комментария")
        if ok:
            self.refresh()

    def cmd_protect(self) -> None:
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None:
            return
        percent, ok = QInputDialog.getInt(
            self, "Защита архива", "Размер записи восстановления (% архива):", 3, 1, 100
        )
        if not ok:
            return

        archive_path = self.archive_path

        def work(ctx: TaskContext):
            backend.add_recovery_record(archive_path, percent, ctx)
            return True

        ok2, _r, error = self._run_task(work, "Добавление записи восстановления")
        if not ok2:
            if error is not None:
                self._report(error)
            return
        self.refresh()
        QMessageBox.information(self, "LinRAR", "Запись восстановления добавлена.")

    def cmd_lock(self) -> None:
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None:
            return
        reply = QMessageBox.question(
            self,
            "Защита архива",
            "Защита запрещает любые дальнейшие изменения этого архива.\n\n"
            "Это нельзя отменить. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        archive_path = self.archive_path

        def work(ctx: TaskContext):
            backend.lock(archive_path, ctx)
            return True

        ok, _r, error = self._run_task(work, "Защита архива")
        if not ok:
            if error is not None:
                self._report(error)
            return
        self.refresh()

    def cmd_repair(self, path: str = "") -> None:
        # Connected to a QAction, so the first argument arrives as the check
        # state; an explicit path only ever comes from a caller in code.
        if isinstance(path, bool) or not path:
            path = self.archive_path or ""
        if not path:
            selected = [i for i in self.list_view.selected_items() if not i.is_dir]
            if len(selected) != 1:
                QMessageBox.information(
                    self, "LinRAR", "Выберите повреждённый архив или сначала откройте его."
                )
                return
            path = selected[0].path

        output_dir = os.path.dirname(path)
        backend = REGISTRY.rar

        def work(ctx: TaskContext):
            return backend.repair(path, output_dir, ctx)

        ok, result, error = self._run_task(
            work, f"Repairing {os.path.basename(path)}"
        )
        if not ok:
            if error is not None:
                self._report(error)
            return
        if result:
            QMessageBox.information(
                self, "LinRAR", f"Восстановленный архив записан в:\n{result}"
            )
        else:
            QMessageBox.warning(
                self,
                "LinRAR",
                "Архив не удалось восстановить. Возможно, он повреждён сильнее, чем "
                "сильно повреждён, или у него нет записи восстановления.",
            )
        if not self.in_archive:
            self._populate_filesystem()

    def cmd_sfx(self) -> None:
        """Turn an existing archive into a self-extracting one.

        Both shapes live behind this one command, an AppImage or rar's own
        ``.sfx`` stub, because "which of the two do I want?" is a question the
        dialog can answer far better than a menu of two similar entries.
        """
        source = self.archive_path
        if source is None:
            selected = [
                i for i in self.list_view.selected_items()
                if not i.is_dir and looks_like_archive(i.name)
            ]
            if len(selected) != 1:
                QMessageBox.information(
                    self, "LinRAR", "Выберите архив или сначала откройте его."
                )
                return
            source = selected[0].path

        if detect_format(source) not in (ArchiveFormat.RAR5, ArchiveFormat.RAR4):
            QMessageBox.information(
                self,
                "LinRAR",
                "Самораспаковывающиеся архивы собираются из RAR-архивов.\n\n"
                "Сначала конвертируйте архив в RAR (Сервис > Конвертировать архивы).",
            )
            return

        # Which kind first, then its options -- and the stub has none, so it
        # goes straight to the converter rather than through a window with
        # every page greyed out.
        chooser = SfxKindDialog(self, archive_path=source)
        if chooser.exec() != SfxKindDialog.DialogCode.Accepted:
            return
        if chooser.chosen == sfx.RAR_STUB:
            self._convert_to_stub(source)
            return

        dialog = SfxDialog(self, archive_path=source)
        if dialog.exec() != SfxDialog.DialogCode.Accepted:
            return
        self._convert_to_appimage(source, dialog.options())

    def _convert_to_appimage(self, source: str, options) -> None:
        default = os.path.splitext(source)[0] + ".AppImage"
        target, _f = QFileDialog.getSaveFileName(
            self, "Сохранить самораспаковывающийся архив", default, "AppImage (*.AppImage)"
        )
        if not target:
            return
        if not self._confirm_appimage_runtime():
            return

        def work(ctx: TaskContext):
            return sfx.build_sfx_appimage(
                source, target, options, ctx, allow_download=True
            )

        ok, result, error = self._run_task(
            work, "Сборка самораспаковывающегося AppImage", os.path.getsize(source), 1
        )
        if not ok:
            if error is not None:
                self._report(error)
            return
        self._appimage_created(str(result))
        if not self.in_archive:
            self._populate_filesystem(os.path.basename(str(result)))

    def _convert_to_stub(self, source: str) -> None:
        """rar's own Linux .sfx stub: it converts the archive in place."""
        backend = REGISTRY.rar

        def work(ctx: TaskContext):
            return backend.convert_to_sfx(source, ctx)

        ok, result, error = self._run_task(work, "Создание SFX-архива")
        if not ok:
            if error is not None:
                self._report(error)
            return
        QMessageBox.information(
            self, "LinRAR", f"Self-extracting archive created:\n{result}"
        )
        if self.in_archive:
            self.close_archive()
        self._populate_filesystem(os.path.basename(str(result)))

    def cmd_password(self) -> None:
        result = PasswordDialog.ask(
            self, os.path.basename(self.archive_path or "")
        )
        if result is None:
            return
        self.password = result[0] or None
        self.key_button.setToolTip(
            "Пароль по умолчанию задан" if self.password else "Пароль по умолчанию не задан"
        )
        self.statusBar().showMessage(
            "Пароль задан" if self.password else "Пароль сброшен", 4000
        )
        if self.in_archive:
            self.refresh()

    def cmd_open_archive(self) -> None:
        path, _f = QFileDialog.getOpenFileName(
            self,
            "Открыть архив",
            self.current_folder,
            "Все архивы (*.rar *.zip *.7z *.tar *.gz *.bz2 *.xz *.iso *.cab);;"
            "RAR archives (*.rar);;ZIP archives (*.zip);;All files (*)",
        )
        if path:
            self.open_archive(path)

    def cmd_change_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Перейти к папке", self.current_folder
        )
        if path:
            self.navigate_to(path)

    def cmd_focus_address(self) -> None:
        """Ctrl+L: type a path. Reveals the address bar if it was hidden."""
        if not self.address_bar.isVisible():
            if SETTINGS.is_locked("view/show_address"):
                self.statusBar().showMessage(
                    "Панель адреса скрыта системным администратором", 6000
                )
                return
            self.act_show_address.setChecked(True)
            self.toggle_address_bar(True)
        edit = self.path_combo.lineEdit()
        self.path_combo.setFocus(Qt.FocusReason.ShortcutFocusReason)
        if edit is not None:
            edit.selectAll()

    def cmd_select_all(self) -> None:
        self.list_view.selectAll()

    def cmd_wizard(self) -> None:
        dialog = WizardDialog(
            self,
            current_folder=self.current_folder,
            archive=self.archive_path or "",
        )
        if dialog.exec() != WizardDialog.DialogCode.Accepted:
            return

        from .dialogs.wizard import TASK_ADD, TASK_CREATE, TASK_UNPACK

        if dialog.task == TASK_UNPACK:
            if not self.open_archive(dialog.archive_path):
                return
            SETTINGS.set("places/extract_folder", dialog.destination)
            self.cmd_extract_to()
        elif dialog.task == TASK_CREATE:
            self.cmd_add(dialog.files)
        elif dialog.task == TASK_ADD:
            self._add_to_existing(dialog.archive_path, dialog.files)

    def _add_to_existing(self, archive: str, files: list[str]) -> None:
        """Add files to an archive that already exists."""
        if not files:
            return
        try:
            backend, fmt = REGISTRY.for_path(archive)
        except OperationError as exc:
            QMessageBox.warning(self, "LinRAR", exc.message)
            return
        # Which formats can be written is ArchiveFormat's to say; listing them
        # again here was a second copy of that answer, free to drift.
        if fmt.read_only:
            QMessageBox.information(
                self,
                "LinRAR",
                f"Файлы нельзя добавить в архив {fmt.label}.\n\n"
                "Обновлять можно только архивы RAR, ZIP и 7z. Используйте Сервис > "
                "Конвертировать архивы, чтобы сначала сменить формат.",
            )
            return

        base = os.path.commonpath(
            [os.path.dirname(os.path.abspath(f)) or "/" for f in files]
        )
        options = CompressOptions(
            archive_path=archive, format=fmt, base_folder=base
        )
        plan = _size_plan(files)

        def work(ctx: TaskContext):
            backend.create(files, options, ctx)
            return archive

        ok, _r, error = self._run_task(
            work,
            f"Добавление в {os.path.basename(archive)}",
            sum(plan.values()),
            len(plan),
            plan=plan,
            ratio_path=archive,
        )
        if not ok:
            if error is not None:
                self._report(error)
            return
        self.statusBar().showMessage(
            f"Добавлено {len(plan)} файл(ов) в {archive}", 5000
        )

    # -- selection ---------------------------------------------------------

    def _selection_mask(self, title: str) -> Optional[str]:
        mask, ok = QInputDialog.getText(
            self, title, "Маска файлов:", text="*.*"
        )
        return mask.strip() if ok and mask.strip() else None

    def _apply_mask(self, mask: str, select: bool) -> None:
        selection = self.list_view.selectionModel()
        model = self.model
        flag = (
            selection.SelectionFlag.Select
            if select
            else selection.SelectionFlag.Deselect
        )
        count = 0
        for row, item in enumerate(model.items):
            if item.is_parent:
                continue
            if fnmatch.fnmatch(item.name.lower(), mask.lower()):
                index = model.index(row, 0)
                selection.select(
                    index, flag | selection.SelectionFlag.Rows
                )
                count += 1
        self.statusBar().showMessage(
            f"{'Selected' if select else 'Deselected'} {count} item(s) "
            f"matching '{mask}'",
            5000,
        )

    def cmd_select_group(self) -> None:
        mask = self._selection_mask("Выбрать группу")
        if mask:
            self._apply_mask(mask, True)

    def cmd_deselect_group(self) -> None:
        mask = self._selection_mask("Снять группу")
        if mask:
            self._apply_mask(mask, False)

    def cmd_invert_selection(self) -> None:
        selection = self.list_view.selectionModel()
        selected = {i.row() for i in selection.selectedRows()}
        selection.clearSelection()
        for row, item in enumerate(self.model.items):
            if item.is_parent or row in selected:
                continue
            selection.select(
                self.model.index(row, 0),
                selection.SelectionFlag.Select | selection.SelectionFlag.Rows,
            )

    # -- file manager operations -------------------------------------------

    def cmd_new_folder(self) -> None:
        if self.in_archive:
            QMessageBox.information(
                self,
                "LinRAR",
                "Папки внутри архива создаются при добавлении файлов с "
                "этим путём.",
            )
            return
        name, ok = QInputDialog.getText(self, "Новая папка", "Имя папки:")
        if not ok or not name.strip():
            return
        name = name.strip()
        if "/" in name or name in (".", ".."):
            QMessageBox.warning(
                self,
                "LinRAR",
                "Имя папки не может содержать '/'.\n\nЧтобы создать вложенные папки, "
                "создавайте их по одной.",
            )
            return
        target = os.path.join(self.current_folder, name)
        try:
            os.makedirs(target, exist_ok=False)
        except FileExistsError:
            QMessageBox.warning(self, "LinRAR", "Эта папка уже существует.")
            return
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось создать папку.\n\n{exc}")
            return
        # Listed and revealed in the tree, then selected: created folders are
        # almost always the next thing the user wants to act on.
        self._populate_filesystem(name)
        self.tree.reload(self.current_folder)
        self.statusBar().showMessage(f"Created {name}", 4000)

    def _clipboard_set(self, paths: list[str], cut: bool) -> None:
        from PyQt6.QtCore import QMimeData
        from PyQt6.QtWidgets import QApplication

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        # Both GNOME and KDE read the intended action from this hint.
        mime.setData(
            "x-special/gnome-copied-files",
            ("cut\n" if cut else "copy\n")
            + "\n".join(QUrl.fromLocalFile(p).toString() for p in paths),
        )
        QApplication.clipboard().setMimeData(mime)
        self._pending_cut = paths if cut else []

    def cmd_copy(self) -> None:
        items = self.list_view.selected_items()
        if not items:
            return
        if self.in_archive:
            self._copy_from_archive(items)
            return
        self._clipboard_set([i.path for i in items], cut=False)
        self.statusBar().showMessage(f"Скопировано {len(items)} объект(ов)", 4000)

    def cmd_cut(self) -> None:
        if self.in_archive:
            QMessageBox.information(
                self, "LinRAR", "Вырезка недоступна внутри архива."
            )
            return
        items = self.list_view.selected_items()
        if not items:
            return
        self._clipboard_set([i.path for i in items], cut=True)
        self.statusBar().showMessage(f"Cut {len(items)} item(s)", 4000)

    def _copy_from_archive(self, items: list[ListingItem]) -> None:
        """Extract to a temp folder, then put the real files on the clipboard."""
        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None:
            return
        workdir = tempfile.mkdtemp(prefix="linrar-copy-")
        self._temp_dirs.append(workdir)
        members = self._expand_selection(items)
        options = ExtractOptions(
            destination=workdir,
            members=members,
            overwrite_mode=OverwriteMode.OVERWRITE,
        )
        archive_path = self.archive_path

        def make_work(password: Optional[str]):
            options.password = password

            def work(ctx: TaskContext):
                backend.extract(archive_path, options, ctx)
                return True

            return work

        ok, _r = self._run_with_password(
            make_work, "Копирование из архива", 0, len(members)
        )
        if not ok:
            return
        roots = [
            os.path.join(workdir, name.split("/", 1)[0])
            for name in {m.split("/", 1)[0] for m in members}
        ]
        self._clipboard_set(sorted(set(roots)), cut=False)
        self.statusBar().showMessage(
            f"Copied {len(items)} item(s) to the clipboard", 5000
        )

    def cmd_paste(self) -> None:
        from PyQt6.QtWidgets import QApplication

        if self.in_archive:
            QMessageBox.information(
                self,
                "LinRAR",
                "Чтобы поместить файлы в этот архив, закройте его и используйте Добавление.",
            )
            return
        mime = QApplication.clipboard().mimeData()
        if not mime.hasUrls():
            return
        sources = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        if not sources:
            return

        cut = bool(getattr(self, "_pending_cut", None))
        errors = []
        for source in sources:
            target = os.path.join(self.current_folder, os.path.basename(source))
            if os.path.abspath(source) == os.path.abspath(target):
                continue
            if os.path.exists(target):
                target = _unique_path(target)
            try:
                if cut and source in self._pending_cut:
                    shutil.move(source, target)
                elif os.path.isdir(source):
                    shutil.copytree(source, target, symlinks=True)
                else:
                    shutil.copy2(source, target)
            except OSError as exc:
                errors.append(f"{os.path.basename(source)}: {exc}")
        self._pending_cut = []
        if errors:
            QMessageBox.warning(
                self, "LinRAR", "Некоторые объекты не удалось вставить:\n\n" + "\n".join(errors)
            )
        elif sources:
            self.statusBar().showMessage(
                f"{'Moved' if cut else 'Copied'} {len(sources)} item(s) here", 5000
            )
        self._populate_filesystem(os.path.basename(sources[0]) if sources else "")
        self.tree.reload(self.current_folder)

    def cmd_copy_path(self) -> None:
        from PyQt6.QtWidgets import QApplication

        items = self.list_view.selected_items()
        if items:
            text = "\n".join(i.path for i in items)
        else:
            text = self.archive_path or self.current_folder
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage("Путь скопирован в буфер обмена", 4000)

    def cmd_properties(self) -> None:
        items = self.list_view.selected_items()
        if not items:
            if self.in_archive and self.archive_info is not None:
                self.cmd_info()
            return
        item = items[0]
        PropertiesDialog(
            self,
            name=item.name,
            path=item.path,
            entry=item.entry,
            archive=self.archive_path or "",
        ).exec()

    def cmd_save_as(self) -> None:
        """Extract one archived file to a location the user picks."""
        if not self.in_archive:
            return
        items = [i for i in self.list_view.selected_items() if not i.is_dir]
        if len(items) != 1:
            QMessageBox.information(self, "LinRAR", "Выберите один файл для сохранения.")
            return
        item = items[0]
        target, _f = QFileDialog.getSaveFileName(
            self, "Сохранить файл как", os.path.join(self.current_folder, item.name)
        )
        if not target:
            return

        backend = self._backend_for_open_archive()
        if backend is None or self.archive_path is None:
            return
        workdir = tempfile.mkdtemp(prefix="linrar-save-")
        self._temp_dirs.append(workdir)
        options = ExtractOptions(
            destination=workdir,
            members=[item.path],
            overwrite_mode=OverwriteMode.OVERWRITE,
        )
        archive_path = self.archive_path

        def make_work(password: Optional[str]):
            options.password = password

            def work(ctx: TaskContext):
                backend.extract(archive_path, options, ctx)
                return True

            return work

        ok, _r = self._run_with_password(
            make_work, f"Extracting {item.name}", item.size, 1
        )
        if not ok:
            return
        source = os.path.join(workdir, item.path)
        if not os.path.isfile(source):
            for root, _dirs, names in os.walk(workdir):
                if item.name in names:
                    source = os.path.join(root, item.name)
                    break
        try:
            shutil.copy2(source, target)
        except OSError as exc:
            QMessageBox.warning(self, "LinRAR", f"Не удалось сохранить файл.\n\n{exc}")
            return
        self.statusBar().showMessage(f"Сохранено в {target}", 5000)

    # -- new tool commands -------------------------------------------------

    def cmd_convert_archives(self) -> None:
        sources = []
        if not self.in_archive:
            sources = [
                i.path for i in self.list_view.selected_items()
                if not i.is_dir and looks_like_archive(i.name)
            ]
        elif self.archive_path:
            sources = [self.archive_path]
        ConvertDialog(self, sources).exec()
        if not self.in_archive:
            self._populate_filesystem()

    def cmd_report(self) -> None:
        if self.archive_info is None:
            QMessageBox.information(
                self, "LinRAR", "Откройте архив, чтобы сформировать отчёт."
            )
            return
        ReportDialog(self, self.archive_info).exec()

    def cmd_profiles(self) -> None:
        dialog = ProfileDialog(self)
        if dialog.exec() == ProfileDialog.DialogCode.Accepted and dialog.chosen:
            self._pending_profile = dialog.chosen
            self.statusBar().showMessage(
                f"Профиль '{dialog.chosen.name}' будет использован для следующего "
                "архива, который вы создадите",
                6000,
            )

    def cmd_passwords(self) -> None:
        PasswordManagerDialog(self).exec()

    def cmd_organize_favorites(self) -> None:
        if FavoritesDialog(self).exec() == FavoritesDialog.DialogCode.Accepted:
            self._rebuild_favorites()

    def cmd_recovery_volumes(self) -> None:
        if self.archive_path is None or self.archive_info is None:
            return
        if not self.archive_info.volume:
            QMessageBox.information(
                self,
                "Тома восстановления",
                "Тома восстановления можно добавлять только к много томному "
                "архив.\n\nСначала создайте архив с 'Разбиение на тома', "
                "затем добавляйте тома восстановления здесь.",
            )
            return
        percent, ok = QInputDialog.getInt(
            self,
            "Добавить томы восстановления",
            "Тома восстановления как процент от числа томов:",
            3, 1, 100,
        )
        if not ok:
            return
        path = self.archive_path
        backend = REGISTRY.rar

        def work(ctx: TaskContext):
            backend.add_recovery_volumes(path, f"{percent}%", ctx)
            return True

        ok2, _r, error = self._run_task(work, "Создание томов восстановления")
        if not ok2:
            if error is not None:
                self._report(error)
            return
        QMessageBox.information(
            self, "LinRAR", "Тома восстановления (.rev) созданы."
        )
        self.refresh()

    def cmd_reconstruct(self) -> None:
        path = self.archive_path
        if path is None:
            selected = [i for i in self.list_view.selected_items() if not i.is_dir]
            if len(selected) != 1:
                QMessageBox.information(
                    self,
                    "LinRAR",
                    "Выберите первый том набора или сначала откройте его.",
                )
                return
            path = selected[0].path
        backend = REGISTRY.rar

        def work(ctx: TaskContext):
            backend.reconstruct_volumes(path, ctx)
            return True

        ok, _r, error = self._run_task(work, "Восстановление томов")
        if not ok:
            if error is not None:
                self._report(error)
            return
        QMessageBox.information(
            self, "LinRAR", "Восстановление томов завершено."
        )
        if not self.in_archive:
            self._populate_filesystem()

    def cmd_checksums(self) -> None:
        """Tools > Calculate checksums, for disk files or archive members.

        Every algorithm is computed in one pass over the bytes, so asking for
        five of them costs no more reading than asking for one.
        """
        from ..core import hashes
        from .dialogs.checksum import ChecksumDialog

        selected = [i for i in self.list_view.selected_items() if not i.is_dir]
        if not selected:
            QMessageBox.information(
                self,
                "LinRAR",
                "Выберите файлы, для которых нужны контрольные суммы."
                + ("\n\nПапки не включаются; выберите файлы внутри них."
                   if self.list_view.selected_items() else ""),
            )
            return

        if self.in_archive:
            members = [item.path for item in selected]
            total = self._selection_bytes(members)
            if total > self.DRAG_LIMIT:
                reply = QMessageBox.question(
                    self,
                    "Вычислить контрольные суммы",
                    f"Эти файлы распаковываются в {format_size(total)} байт, что "
                    "has to be written to a temporary folder first.\n\n"
                    "Продолжить?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            workdir = self._stage_members(members, "linrar-checksum-")
            if workdir is None:
                return
            # One walk of the scratch folder answers where every member
            # landed; walking it once per member turned a hundred files into
            # a hundred walks of a hundred files.
            staged_index = _index_by_name(workdir)
            files = []
            for item in selected:
                staged = os.path.join(workdir, item.path)
                if not os.path.isfile(staged):
                    staged = staged_index.get(item.name) or staged
                files.append((item.path, staged))
        else:
            files = [(item.name, item.path) for item in selected]

        def work(ctx: TaskContext):
            return hashes.digest_files(files, hashes.ALGORITHMS, ctx)

        ok, results, error = self._run_task(
            work,
            f"Подсчёт контрольных сумм: {len(files)} файл(ов)",
            sum(i.size for i in selected),
            len(files),
        )
        if not ok:
            if error is not None:
                self._report(error)
            return
        if results:
            ChecksumDialog(self, list(results)).exec()

    def cmd_help_topics(self) -> None:
        HelpDialog(self).exec()

    def cmd_shortcuts(self) -> None:
        HelpDialog(self, page=HelpDialog.SHORTCUTS).exec()

    # ------------------------------------------------------------------
    # customization
    # ------------------------------------------------------------------

    def _apply_policy(self) -> None:
        """Grey out every menu entry whose setting is not the user's to change.

        Without this the menu would still toggle, the view would still change,
        and nothing would be remembered, which reads as a bug rather than as
        a decision somebody made on purpose.
        """
        self.locked_settings = policy.guard_actions({
            "view/show_tree": self.act_show_tree,
            "view/show_comment": self.act_show_comment,
            "toolbar/style": self.act_toolbar_text,
            "view/show_hidden": self.act_show_hidden,
            "view/show_toolbar": self.act_show_toolbar,
            "view/show_address": self.act_show_address,
            "view/show_status": self.act_show_status,
            "view/grid_lines": self.act_grid_lines,
            "view/alternate_rows": self.act_alternate_rows,
            # The corner button and the toolbar button are the same action.
            "view/theme": self.act_themes,
        })
        # A group of mutually exclusive entries stands for one setting, so it
        # is all of them or none.
        for key, group in (
            ("view/mode", self.view_mode_actions),
            ("view/tree_side", self.tree_side_actions),
            ("view/comment_side", self.comment_side_actions),
        ):
            if not SETTINGS.is_locked(key):
                continue
            policy.guard_actions([(key, action) for action in group.values()])
            if key not in self.locked_settings:
                self.locked_settings.append(key)
        if SETTINGS.is_locked("view/theme") and (
                "view/theme" not in self.locked_settings):
            self.locked_settings.append("view/theme")

    def set_view_mode(self, mode: str) -> None:
        """Switch the file pane between Details, List, icons and tiles."""
        mode = mode if mode in filelist.VIEW_MODES else filelist.DETAILS
        SETTINGS.set("view/mode", mode)
        self.apply_view_options()

    def apply_view_options(self) -> None:
        """Push every saved file-list preference onto the pane."""
        mode = SETTINGS.get("view/mode")
        if mode not in filelist.VIEW_MODES:
            mode = filelist.DETAILS
        self.list_view.set_mode(mode)
        self.list_view.set_row_spacing(
            filelist.ROW_SPACING.get(SETTINGS.get("view/row_height"), 4)
        )
        self.list_view.set_grid_lines(bool(SETTINGS.get("view/grid_lines")))
        self.list_view.set_alternating(
            bool(SETTINGS.get("view/alternate_rows"))
        )
        for name, action in self.view_mode_actions.items():
            action.setChecked(name == mode)
        self.act_grid_lines.setChecked(bool(SETTINGS.get("view/grid_lines")))
        self.act_alternate_rows.setChecked(
            bool(SETTINGS.get("view/alternate_rows"))
        )
        self._build_columns_menu()

    def apply_layout(self) -> None:
        """Put the tree, comment pane and bars where the settings say."""
        # -- folder tree side --
        tree_width = max(self.tree.width(), 160)
        want = 1 if SETTINGS.get("view/tree_side") == "right" else 0
        if self.splitter.indexOf(self.tree) != want:
            self.splitter.insertWidget(want, self.tree)
            total = sum(self.splitter.sizes()) or self.width()
            self.splitter.setSizes(
                [total - tree_width, tree_width] if want
                else [tree_width, total - tree_width]
            )
        self.splitter.setStretchFactor(0, 0 if want == 0 else 1)
        self.splitter.setStretchFactor(1, 1 if want == 0 else 0)
        self.tree.setVisible(bool(SETTINGS.get("view/show_tree")))

        # -- comment pane side --
        want_comment = 0 if SETTINGS.get("view/comment_side") == "top" else 1
        if self.right_splitter.indexOf(self.comment_pane) != want_comment:
            self.right_splitter.insertWidget(want_comment, self.comment_pane)
        self.right_splitter.setStretchFactor(want_comment, 0)
        self.right_splitter.setStretchFactor(1 - want_comment, 1)
        self._show_comment_pane(bool(SETTINGS.get("view/show_comment")))

        # -- bars --
        area = (
            Qt.ToolBarArea.BottomToolBarArea
            if SETTINGS.get("view/toolbar_area") == "bottom"
            else Qt.ToolBarArea.TopToolBarArea
        )
        if self.toolBarArea(self.toolbar) != area:
            self.addToolBar(area, self.toolbar)
        self.toolbar.setVisible(bool(SETTINGS.get("view/show_toolbar")))
        self.address_bar.setVisible(bool(SETTINGS.get("view/show_address")))
        self.statusBar().setVisible(bool(SETTINGS.get("view/show_status")))

        for name, action in (
            ("show_toolbar", self.act_show_toolbar),
            ("show_address", self.act_show_address),
            ("show_status", self.act_show_status),
            ("show_tree", self.act_show_tree),
            ("show_comment", self.act_show_comment),
        ):
            action.setChecked(bool(SETTINGS.get(f"view/{name}")))
        for side, action in self.tree_side_actions.items():
            action.setChecked(SETTINGS.get("view/tree_side") == side)
        for side, action in self.comment_side_actions.items():
            action.setChecked(SETTINGS.get("view/comment_side") == side)

    def set_tree_side(self, side: str) -> None:
        SETTINGS.set("view/tree_side", side if side == "right" else "left")
        self.apply_layout()

    def set_comment_side(self, side: str) -> None:
        SETTINGS.set("view/comment_side", side if side == "top" else "bottom")
        self.apply_layout()

    def toggle_toolbar(self, checked: bool) -> None:
        SETTINGS.set("view/show_toolbar", checked)
        self.toolbar.setVisible(checked)

    def toggle_address_bar(self, checked: bool) -> None:
        SETTINGS.set("view/show_address", checked)
        self.address_bar.setVisible(checked)

    def toggle_status_bar(self, checked: bool) -> None:
        SETTINGS.set("view/show_status", checked)
        self.statusBar().setVisible(checked)

    def toggle_grid_lines(self, checked: bool) -> None:
        SETTINGS.set("view/grid_lines", checked)
        self.list_view.set_grid_lines(checked)

    def toggle_alternate_rows(self, checked: bool) -> None:
        SETTINGS.set("view/alternate_rows", checked)
        self.list_view.set_alternating(checked)

    def cmd_customize(self) -> None:
        """Options > Customize: toolbar, file list and layout in one place."""
        dialog = CustomizeDialog(self)
        dialog.applied.connect(self._apply_customization)
        if dialog.exec() == CustomizeDialog.DialogCode.Accepted:
            self._apply_customization()

    def _apply_customization(self) -> None:
        self.rebuild_toolbar()
        self.apply_view_options()
        self.apply_layout()

    def cmd_reset_layout(self) -> None:
        reply = QMessageBox.question(
            self,
            "Сбросить интерфейс",
            "Вернуть панель, список файлов и макет окна к тому, как "
            "их доставляет LinRAR?\n\nВаши архивы и другие настройки не задеты.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        SETTINGS.reset(
            "toolbar/items", "toolbar/icon_size", "toolbar/style",
            "view/mode", "view/tree_side", "view/comment_side",
            "view/show_toolbar", "view/show_address", "view/show_status",
            "view/toolbar_area", "view/row_height", "view/grid_lines",
            "view/alternate_rows", "view/show_tree", "view/show_comment",
            "geometry/columns", "geometry/splitter",
        )
        SETTINGS.sync()
        self.list_view.reset_columns()
        self.list_view.configure_columns(self.in_archive)
        self._apply_customization()
        self.sort_by(0, False)
        self.statusBar().showMessage("Интерфейс сброшен", 3000)

    def cmd_settings(self) -> None:
        if SettingsDialog(self).exec() != SettingsDialog.DialogCode.Accepted:
            return
        chosen = theme.resolve(SETTINGS.get("view/theme"))
        if chosen != theme.active():
            self.set_theme(chosen)
        self.act_show_hidden.setChecked(SETTINGS.get("view/show_hidden"))
        self._apply_customization()
        self.refresh()

    def cmd_benchmark(self) -> None:
        BenchmarkDialog(self).exec()

    def cmd_dependencies(self) -> None:
        DependenciesDialog(self).exec()
        # Tool availability may have changed, so re-evaluate what is possible.
        REGISTRY.refresh()
        self._update_actions()
        self.update_dependency_state()

    def cmd_check_updates(self) -> None:
        """Help > Check for updates, asked for deliberately.

        Imported here rather than at the top of the module: the updater pulls
        in the network stack, and a session that never asks for an update
        should never pay for it.
        """
        from .dialogs.update import open_updater
        from .. import version as versions

        open_updater(self)
        if versions.restart_pending():
            # The files on disk are the new version; this process is not.  Say
            # so where it stays said, rather than only in a dialog that has
            # just been closed.
            self.statusBar().showMessage(
                f"LinRAR {versions.installed_version()} is installed: "
                f"restart to use it (running {versions.__version__})", 0
            )

    def start_update_check(self) -> None:
        """The quiet check at start-up, when the user has asked for one."""
        # The settings are read before the import, not after: pulling in the
        # updater costs every launch the network stack, and a session with
        # update checks switched off should never load it at all.
        if not (SETTINGS.get("update/check_on_start")
                or SETTINGS.get("update/automatic")):
            return
        from .dialogs.update import StartupCheck

        if not StartupCheck.wanted():
            return
        # Kept on the window: a check scheduled on a timer must outlive the
        # call that scheduled it.
        self._startup_check = StartupCheck(self)
        self._startup_check.schedule()

    def cmd_about(self) -> None:
        AboutDialog(self).exec()

    def cmd_add_favorite(self) -> None:
        target = self.archive_path or self.current_folder
        favorites = SETTINGS.favorites()
        if target not in favorites:
            favorites.append(target)
            SETTINGS.set_favorites(favorites)
            self._rebuild_favorites()
        self.statusBar().showMessage(f"Добавлено в избранное: {target}", 4000)

    def _rebuild_favorites(self) -> None:
        self.favorites_menu.clear()
        self.favorites_menu.addAction(self.act_add_favorite)
        self.favorites_menu.addAction(self.act_organize_favorites)
        favorites = SETTINGS.favorites()
        if favorites:
            self.favorites_menu.addSeparator()
        for entry in favorites:
            is_dir = os.path.isdir(entry)
            action = self.favorites_menu.addAction(
                icons.icon("folder" if is_dir else "archive-small"), entry
            )
            action.triggered.connect(
                lambda _checked=False, path=entry: (
                    self.navigate_to(path) if os.path.isdir(path)
                    else self.open_archive(path)
                )
            )
        if favorites:
            self.favorites_menu.addSeparator()
            clear = self.favorites_menu.addAction("Очистить избранное")
            clear.triggered.connect(self._clear_favorites)

    def _clear_favorites(self) -> None:
        SETTINGS.set_favorites([])
        self._rebuild_favorites()

    # -- recently opened archives -----------------------------------------

    def _rebuild_recent(self) -> None:
        """Fill File > Open recent, dropping anything that has since gone."""
        menu = getattr(self, "recent_menu", None)
        if menu is None:
            return
        menu.clear()
        entries = [path for path in SETTINGS.recent() if os.path.isfile(path)]
        if not entries:
            empty = menu.addAction("Архивы ещё не открыты")
            empty.setEnabled(False)
            return
        for index, path in enumerate(entries, start=1):
            # Alt+1..9 inside the menu, the way every file menu numbers these.
            prefix = f"&{index}  " if index < 10 else "    "
            action = menu.addAction(
                icons.icon("archive-small"), prefix + _shorten_path(path)
            )
            action.setToolTip(path)
            action.triggered.connect(
                lambda _checked=False, target=path: self.open_archive(target)
            )
        menu.addSeparator()
        clear = menu.addAction("Очистить список")
        clear.triggered.connect(self._clear_recent)

    def _clear_recent(self) -> None:
        SETTINGS.set_recent([])
        self._rebuild_recent()
        self.statusBar().showMessage("Недавние архивы очищены", 3000)

    # -- appearance --------------------------------------------------------

    def set_theme(self, name: str) -> None:
        """Repaint the whole application in *name*.

        A built-in mode or an installed theme pack's id; anything else falls
        back to the light theme, which is also what happens when the pack the
        settings file names has since been uninstalled.
        """
        name = theme.resolve(name)
        SETTINGS.set("view/theme", name)
        SETTINGS.sync()

        app = QApplication.instance()
        if app is not None:
            theme.apply(app, name)

        self._refresh_icons()
        self._sync_theme_widgets()
        # Icons already handed out to items belong to the old build, so the
        # listing and the tree are filled in again from the new one.
        if self.in_archive:
            self.refresh()
        else:
            self.tree.show_filesystem(self.current_folder)
            self._populate_filesystem()
        self._update_path_combo(self.archive_path or self.current_folder)
        self._rebuild_favorites()
        self.statusBar().showMessage(f"{theme.label(name)} theme applied", 2500)

    def cmd_themes(self) -> None:
        """Options > Themes: the chooser, with a live preview."""
        from .dialogs.themes import ThemeManagerDialog

        ThemeManagerDialog(self).exec()
        self._sync_theme_widgets()

    def _sync_theme_widgets(self) -> None:
        """Say which theme the Themes button would open on."""
        self.act_themes.setToolTip(
            f"Темы: {theme.label(theme.active())} используется.\n"
            "Выберите другую или установите загруженную."
        )
        self.act_themes.setStatusTip(
            f"Выберите тему; {theme.label(theme.active())} используется"
        )

    def _refresh_icons(self) -> None:
        """Re-issue every icon from the build that matches the new theme."""
        for action in self.findChildren(QAction):
            name = action.property("iconName")
            if name:
                action.setIcon(icons.icon(name))
        self.setWindowIcon(icons.icon("app"))
        for button in (self.disk_button, self.key_button):
            name = button.property("iconName")
            button.setIcon(icons.icon(name))

    # -- view toggles ------------------------------------------------------

    def toggle_tree(self, checked: bool) -> None:
        self.tree.setVisible(checked)
        SETTINGS.set("view/show_tree", checked)

    def toggle_comment(self, checked: bool) -> None:
        self._show_comment_pane(checked)
        SETTINGS.set("view/show_comment", checked)

    def _show_comment_pane(self, visible: bool) -> None:
        """Show/hide the comment pane, giving it real height when revealed.

        A splitter child that was hidden when the splitter last laid out keeps a
        zero size, so it must be re-proportioned explicitly.
        """
        self.comment_pane.setVisible(visible)
        if visible:
            total = sum(self.right_splitter.sizes()) or self.height()
            comment = min(110, max(70, total // 5))
            self.right_splitter.setSizes([total - comment, comment])

    def toggle_toolbar_text(self, checked: bool) -> None:
        """The quick on/off for captions; Customize offers all four styles."""
        current = SETTINGS.get("toolbar/style")
        SETTINGS.set(
            "toolbar/style",
            ("under" if current == "icon" else current) if checked else "icon",
        )
        self.rebuild_toolbar()

    def toggle_hidden(self, checked: bool) -> None:
        SETTINGS.set("view/show_hidden", checked)
        # A dot file is a disk idea, not an archive one: re-reading the whole
        # archive to answer it would cost a listing (and a password prompt on
        # an encrypted one) for a setting that cannot change what is shown.
        if self.in_archive:
            return
        self._populate_filesystem(self._current_name())
        self.tree.reload(self.current_folder)

    # -- shutdown ----------------------------------------------------------

    def closeEvent(self, event) -> None:
        running = [
            t for t in [self._task, *self._background_tasks]
            if t is not None and t.isRunning()
        ]
        if running:
            reply = QMessageBox.question(
                self,
                "LinRAR",
                "Операция ещё выполняется. Отменить её и выйти?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            for task in running:
                task.cancel()
            for task in running:
                task.wait(3000)

        SETTINGS.save_geometry("main", self.saveGeometry())
        SETTINGS.save_geometry("splitter", self.splitter.saveState())
        SETTINGS.save_geometry("columns", self.list_view.header_state())
        SETTINGS.sync()
        for path in self._temp_dirs:
            shutil.rmtree(path, ignore_errors=True)
        super().closeEvent(event)


class _StoredPasswords:
    """The saved passwords that fit one archive, offered one at a time.

    Tools > Organize passwords has always been able to *hold* a password; this
    is what makes holding one worth anything.  Each is tried once, in the order
    :meth:`~linrar.core.passwords.PasswordStore.candidates_for` ranks them
    (a specific mask before a catch-all), and only when they are exhausted is
    the user asked.  Reading the store is deliberately never fatal: a keyring
    that will not answer must not stop an archive from opening.
    """

    def __init__(self, archive_path: str = "") -> None:
        self._queue: list[str] = []
        self._taken: set[str] = set()
        if not archive_path:
            return
        try:
            from ..core.passwords import PASSWORDS

            self._queue = PASSWORDS.candidates_for(os.path.basename(archive_path))
        except Exception:  # noqa: BLE001 - a broken store is not a broken archive
            self._queue = []

    def next_after(self, failed: Optional[str]) -> Optional[str]:
        """The next untried saved password, or ``None`` to ask the user."""
        while self._queue:
            candidate = self._queue.pop(0)
            if candidate and candidate != failed and candidate not in self._taken:
                self._taken.add(candidate)
                return candidate
        return None

    def used(self, password: Optional[str]) -> bool:
        """Did *password* come from the store rather than from the user?"""
        return bool(password) and password in self._taken


def _size_plan(paths: list[str]) -> dict[str, int]:
    """Every file a selection covers, with its size, folders walked."""
    plan: dict[str, int] = {}
    for item in paths:
        if os.path.isdir(item):
            for root, _dirs, names in os.walk(item):
                for name in names:
                    full = os.path.join(root, name)
                    try:
                        plan[full] = os.path.getsize(full)
                    except OSError:
                        plan[full] = 0
        else:
            try:
                plan[item] = os.path.getsize(item)
            except OSError:
                plan[item] = 0
    return plan


def _member_plan(info: ArchiveInfo, members: list[str]) -> dict[str, int]:
    """The members an operation will touch, with their unpacked sizes.

    An empty *members* list means the whole archive, which is what "extract
    with nothing selected" and "test" both mean.
    """
    wanted = set(members) if members else None
    return {
        entry.name: entry.size
        for entry in info.entries
        if not entry.is_dir and (wanted is None or entry.name in wanted)
    }


def _shorten_path(path: str, limit: int = 58) -> str:
    """A path that fits in a menu: home as ``~``, the middle as ``...``."""
    home = os.path.expanduser("~")
    shown = "~" + path[len(home):] if path.startswith(home + os.sep) else path
    if len(shown) <= limit:
        return shown
    name = os.path.basename(shown)
    room = limit - len(name) - 4
    return (shown[:room] + ".../" + name) if room > 4 else ".../" + name


def _index_by_name(folder: str) -> dict[str, str]:
    """base name -> where it is, from one walk of *folder*.

    Extraction may or may not keep a member's folders, so finding the file it
    produced means looking for the name.  Doing that per member walked the
    whole tree per member; this walks it once.
    """
    index: dict[str, str] = {}
    for root, _dirs, names in os.walk(folder):
        for name in names:
            index.setdefault(name, os.path.join(root, name))
    return index


def _unique_path(target: str) -> str:
    """``name(1).ext`` style path used when pasting over an existing name."""
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(target)
    index = 1
    while os.path.exists(f"{stem}({index}){ext}"):
        index += 1
    return f"{stem}({index}){ext}"


def _archive_stem(path: str) -> str:
    """"foo.part01.rar" -> "foo", "foo.tar.gz" -> "foo"."""
    name = os.path.basename(path)
    for _ in range(2):
        stem, ext = os.path.splitext(name)
        if ext.lower() in (".rar", ".zip", ".7z", ".gz", ".bz2", ".xz", ".tar", ".zst"):
            name = stem
        else:
            break
    if name.lower().endswith(".part01") or name.lower().endswith(".part1"):
        name = name.rsplit(".", 1)[0]
    return name or "extracted"
