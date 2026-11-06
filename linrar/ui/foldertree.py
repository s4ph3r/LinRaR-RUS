"""The optional left-hand folder tree (WinRAR's "Folders" pane)."""

from __future__ import annotations

import os
from typing import Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QTreeWidget, QTreeWidgetItem

from ..core.settings import SETTINGS
from . import icons

#: Above this many subfolders, a branch is opened without first looking
#: inside each child to see whether it deserves an expander.
_PROBE_LIMIT = 256

_PATH_ROLE = Qt.ItemDataRole.UserRole
_LOADED_ROLE = Qt.ItemDataRole.UserRole + 1


class FolderTree(QTreeWidget):
    """Shows disk folders, or the folder structure inside the open archive.

    Disk branches are filled in on expand so opening a deep home directory stays
    instant.
    """

    folderSelected = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setIconSize(_size(16))
        self.setAnimated(False)
        self.setExpandsOnDoubleClick(True)
        self._archive_mode = False
        self._suppress = False
        self._archive_children: Callable[[str], list[str]] = lambda _f: []

        self.itemExpanded.connect(self._on_expanded)
        self.itemSelectionChanged.connect(self._on_selection)

    # -- disk mode ---------------------------------------------------------

    def show_filesystem(self, current: str = "") -> None:
        self._archive_mode = False
        self._suppress = True
        self.clear()

        root = QTreeWidgetItem(self, ["/"])
        root.setIcon(0, icons.icon("disk"))
        root.setData(0, _PATH_ROLE, "/")
        root.setData(0, _LOADED_ROLE, False)
        root.setChildIndicatorPolicy(
            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        )

        home = os.path.expanduser("~")
        home_item = QTreeWidgetItem(self, [os.path.basename(home) or "home"])
        home_item.setIcon(0, icons.icon("folder"))
        home_item.setData(0, _PATH_ROLE, home)
        home_item.setData(0, _LOADED_ROLE, False)
        home_item.setChildIndicatorPolicy(
            QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        )

        self._suppress = False
        if current:
            self.reveal(current)
        else:
            self.expandItem(home_item)

    def _populate(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _LOADED_ROLE):
            return
        item.setData(0, _LOADED_ROLE, True)
        path = item.data(0, _PATH_ROLE)
        if not path or not os.path.isdir(path):
            return
        # Symlinked folders are followed here (but not when counting children,
        # which is what stops a self-referential link from hanging the tree).
        hidden = bool(SETTINGS.get("view/show_hidden"))
        try:
            names = sorted(
                (e for e in os.scandir(path) if e.is_dir(follow_symlinks=True)),
                key=lambda e: e.name.lower(),
            )
        except OSError:
            return
        names = [e for e in names if hidden or not e.name.startswith(".")]
        # Whether each child has children of its own takes a directory read
        # per child.  For an ordinary folder that is what keeps every twisty
        # honest; for one holding hundreds of folders it is hundreds of reads
        # before the branch can open, so there the twisty is shown on trust
        # and taken away if opening the folder finds nothing inside.
        probe = len(names) <= _PROBE_LIMIT
        icon = icons.icon("folder")
        for entry in names:
            child = QTreeWidgetItem(item, [entry.name])
            child.setIcon(0, icon)
            child.setData(0, _PATH_ROLE, entry.path)
            child.setData(0, _LOADED_ROLE, False)
            if not probe or _has_subdirs(entry.path, hidden):
                child.setChildIndicatorPolicy(
                    QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
                )
            else:
                child.setChildIndicatorPolicy(
                    QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator
                )
        if item.childCount() == 0:
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator
            )

    def reload(self, path: str) -> None:
        """Re-read one branch, for when a folder is created or deleted.

        Only the branch is thrown away, so every other branch the user opened
        stays open, which is the whole point of not rebuilding the tree.
        """
        if self._archive_mode or not path:
            return
        node = self._find_by_path(self.invisibleRootItem(), os.path.abspath(path))
        if node is None:
            self.reveal(path)
            return
        expanded = {
            node.child(i).text(0)
            for i in range(node.childCount())
            if node.child(i).isExpanded()
        }
        self._suppress = True
        try:
            node.takeChildren()
            node.setData(0, _LOADED_ROLE, False)
            self._populate(node)
            for index in range(node.childCount()):
                child = node.child(index)
                if child.text(0) in expanded:
                    child.setExpanded(True)
        finally:
            self._suppress = False

    def reveal(self, path: str) -> None:
        """Expand down to *path* and select it."""
        if self._archive_mode:
            return
        path = os.path.abspath(path)
        self._suppress = True
        try:
            home = os.path.expanduser("~")
            if path == home or path.startswith(home + os.sep):
                root = self.topLevelItem(1)
                base = home
            else:
                root = self.topLevelItem(0)
                base = "/"
            if root is None:
                return
            self._populate(root)
            root.setExpanded(True)

            remainder = os.path.relpath(path, base)
            node = root
            if remainder not in (".", ""):
                for part in remainder.split(os.sep):
                    self._populate(node)
                    node.setExpanded(True)
                    match = None
                    for i in range(node.childCount()):
                        if node.child(i).text(0) == part:
                            match = node.child(i)
                            break
                    if match is None:
                        break
                    node = match
            self._populate(node)
            self.setCurrentItem(node)
            self.scrollToItem(node)
        finally:
            self._suppress = False

    # -- archive mode ------------------------------------------------------

    def show_archive(
        self,
        archive_name: str,
        folders: Optional[list[str]] = None,
        children: Optional[Callable[[str], list[str]]] = None,
    ) -> None:
        """Render the archive's internal folder structure.

        *children* answers "which folders are directly inside this one?" for
        a folder path ("" being the archive's root).  Branches are filled in
        as they are opened, exactly as the disk tree does: an archive with
        fifty thousand folders used to build fifty thousand tree items before
        its window could appear, nearly all of them inside branches nobody
        ever opens.  A plain list of *folders* is still accepted.
        """
        self._archive_mode = True
        self._suppress = True
        self.clear()
        self._archive_children = children or _children_from(folders or [])

        root = QTreeWidgetItem(self, [archive_name])
        root.setIcon(0, icons.icon("archive-small"))
        root.setData(0, _PATH_ROLE, "")
        root.setData(0, _LOADED_ROLE, False)
        self._populate_archive_node(root)
        root.setExpanded(True)
        self.setCurrentItem(root)
        self._suppress = False

    def _populate_archive_node(self, item: QTreeWidgetItem) -> None:
        if item.data(0, _LOADED_ROLE):
            return
        item.setData(0, _LOADED_ROLE, True)
        folder = item.data(0, _PATH_ROLE) or ""
        icon = icons.icon("folder")
        for key in sorted(
            self._archive_children(folder),
            key=lambda path: path.rsplit("/", 1)[-1].lower(),
        ):
            node = QTreeWidgetItem(item, [key.rsplit("/", 1)[-1]])
            node.setIcon(0, icon)
            node.setData(0, _PATH_ROLE, key)
            node.setData(0, _LOADED_ROLE, False)
            node.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
                if self._archive_children(key)
                else QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator
            )

    def select_archive_folder(self, folder: str) -> None:
        if not self._archive_mode:
            return
        node = self.topLevelItem(0)
        if node is None:
            return
        self._suppress = True
        try:
            # Opened branch by branch down to the folder, since the branches
            # on the way may never have been filled in.
            path = ""
            for part in [p for p in folder.split("/") if p]:
                self._populate_archive_node(node)
                node.setExpanded(True)
                path = f"{path}/{part}" if path else part
                match = None
                for index in range(node.childCount()):
                    if node.child(index).data(0, _PATH_ROLE) == path:
                        match = node.child(index)
                        break
                if match is None:
                    break
                node = match
            self.setCurrentItem(node)
            self.scrollToItem(node)
        finally:
            self._suppress = False

    def _find_by_path(
        self, node: QTreeWidgetItem, target: str
    ) -> Optional[QTreeWidgetItem]:
        for i in range(node.childCount()):
            child = node.child(i)
            if child.data(0, _PATH_ROLE) == target:
                return child
            found = self._find_by_path(child, target)
            if found is not None:
                return found
        return None

    # -- events ------------------------------------------------------------

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        if self._archive_mode:
            self._populate_archive_node(item)
        else:
            self._populate(item)

    def _on_selection(self) -> None:
        if self._suppress:
            return
        item = self.currentItem()
        if item is None:
            return
        path = item.data(0, _PATH_ROLE)
        if path is not None:
            self.folderSelected.emit(path)


def _has_subdirs(path: str, hidden: bool = False) -> bool:
    """Is there anything below *path* worth an expander?

    Asked the same way :meth:`FolderTree._populate` fills the branch
    (symlinks followed), so a folder never offers a twisty that opens on
    nothing, nor hides children it would happily list.
    """
    try:
        with os.scandir(path) as it:
            for entry in it:
                if entry.name.startswith(".") and not hidden:
                    continue
                if entry.is_dir(follow_symlinks=True):
                    return True
    except OSError:
        return False
    return False


def _children_from(folders: list[str]) -> Callable[[str], list[str]]:
    """Turn a flat list of folder paths into a "children of" lookup."""
    table: dict[str, dict[str, None]] = {}
    for folder in folders:
        parts = [part for part in folder.split("/") if part]
        for depth in range(1, len(parts) + 1):
            key = "/".join(parts[:depth])
            parent = "/".join(parts[: depth - 1])
            table.setdefault(parent, {})[key] = None
    return lambda folder: list(table.get(folder, ()))


def _size(value: int):
    from PyQt6.QtCore import QSize

    return QSize(value, value)
