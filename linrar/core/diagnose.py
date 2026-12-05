"""Working out *why* something could not be opened, in words a person can use.

An archiver spends a good part of its life being handed files that are not
archives: a download that was really an HTML error page, a ``.rar`` that is the
second volume of a set, a file on a disk that is no longer mounted, a format
that needs a tool nobody installed.  The command line tools answer all of those
with roughly the same shrug: "cannot open", exit code 6. Passing that
along makes the application look broken when the file is the problem.

So before anything is reported, the file is inspected: what it is, what it
claims to be, how big it is, whether it can be read at all, which tool would
open it and whether that tool exists.  :func:`describe` turns the result into a
headline, an explanation, a table of facts, concrete suggestions, and a block
of technical detail that can be pasted into a bug report.  The dialog in
:mod:`linrar.ui.dialogs.problem` renders it; nothing here imports Qt, so it is
equally usable from the command line and from the tests.
"""

from __future__ import annotations

import os
import stat as stat_module
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from .models import ArchiveFormat, PasswordRequired, format_size_short
from .registry import (
    REGISTRY,
    detect_format_source,
    first_volume,
    looks_like_archive,
    volume_number,
)

#: Things the dialog may offer to do about a problem.  The UI decides which of
#: them it can actually carry out; this module only says which make sense.
ACTION_DEPENDENCIES = "dependencies"
ACTION_FIRST_VOLUME = "first-volume"
ACTION_OPEN_EXTERNAL = "open-external"
ACTION_VIEW = "view"
ACTION_REPAIR = "repair"
ACTION_PARENT = "parent"
ACTION_RETRY = "retry"

#: What the leading bytes say a file really is, when it is not an archive.
#: Only used for the explanation, never to decide what to do, so a wrong guess
#: costs nothing.
_CONTENT_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\x7fELF", "программа Linux или разделяемая библиотека (ELF)"),
    (b"MZ", "программа Windows (.exe/.dll)"),
    (b"%PDF-", "документ PDF"),
    (b"\x89PNG\r\n\x1a\n", "изображение PNG"),
    (b"\xff\xd8\xff", "изображение JPEG"),
    (b"GIF87a", "изображение GIF"),
    (b"GIF89a", "изображение GIF"),
    (b"BM", "растровое изображение"),
    (b"\x00\x00\x01\x00", "значок Windows"),
    (b"SQLite format 3\x00", "база данных SQLite"),
    (b"OggS", "мультимедиа файл Ogg"),
    (b"fLaC", "аудио файл FLAC"),
    (b"ID3", "аудио файл MP3"),
    (b"\x1a\x45\xdf\xa3", "видео Matroska/WebM"),
    (b"%!PS", "документ PostScript"),
    (b"\xca\xfe\xba\xbe", "Java class файл"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "старый документ Office (Word/Excel)"),
    (b"-----BEGIN ", "ключ или сертификат PEM"),
    (b"\x00asm", "модуль WebAssembly"),
    (b"wOFF", "веб-шрифт"),
    (b"\x00\x01\x00\x00\x00", "шрифт TrueType"),
    (b"OTTO", "шрифт OpenType"),
    (b"<?xml", "документ XML"),
    (b"<!DOCTYPE", "документ HTML"),
    (b"<html", "документ HTML"),
    (b"#!", "скрипт"),
)

#: How much of the file the details block shows.
_DUMP_BYTES = 64


@dataclass
class FileFacts:
    """Everything cheap that can be learned about a path without opening it."""

    path: str
    exists: bool = False
    kind: str = "missing"          # file, directory, symlink, socket, ...
    size: int = 0
    readable: bool = False
    mtime: Optional[datetime] = None
    link_target: str = ""
    broken_link: bool = False
    extension: str = ""
    magic: bytes = b""
    format: ArchiveFormat = ArchiveFormat.UNKNOWN
    format_source: str = ""        # content, sfx, name or ""
    content: str = ""              # what the bytes look like, if not an archive
    volume: int = 0
    first_volume: str = ""
    tool: str = ""
    package: str = ""
    tool_installed: bool = True
    error: str = ""                # why the inspection itself failed

    @property
    def is_archive(self) -> bool:
        return self.format is not ArchiveFormat.UNKNOWN

    @property
    def confirmed(self) -> bool:
        """Is the format proven by the file's contents rather than its name?

        The difference matters: LinRAR still *tries* a file that only looks
        like an archive by its extension (some old tar variants carry no
        signature at all), but it must never tell the user a text file is a
        RAR archive just because somebody renamed it.
        """
        return self.format_source in ("content", "sfx")

    @property
    def mislabelled(self) -> bool:
        """Named like an archive, but the bytes say it is something else."""
        return bool(self.content) and not self.confirmed

    @property
    def named_like_archive(self) -> bool:
        return looks_like_archive(self.path)

    @property
    def missing_tool(self) -> bool:
        return bool(self.tool) and not self.tool_installed

    def rows(self) -> list[tuple[str, str]]:
        """The fact table shown in the dialog, in a fixed, readable order."""
        rows: list[tuple[str, str]] = [("Файл", os.path.basename(self.path))]
        rows.append(("Папка", os.path.dirname(self.path) or "/"))
        if not self.exists:
            rows.append(("Статус", "не существует"))
            return rows
        rows.append(("Тип", _KIND_LABELS.get(self.kind, self.kind)))
        if self.link_target:
            rows.append(
                ("Указывает на",
                 self.link_target + (" (битая)" if self.broken_link else ""))
            )
        if self.kind == "file":
            size = format_size_short(self.size)
            if self.size >= 1024:
                size += f"  ({self.size:,} байт)".replace(",", " ")
            rows.append(("Размер", size))
        if self.mtime:
            rows.append(("Изменён", self.mtime.strftime("%Y-%m-%d %H:%M:%S")))
        rows.append(("Читаем", "да" if self.readable else "нет"))
        if self.is_archive:
            rows.append(("Определён как", f"{self.format.label} "
                                        f"({_SOURCE_LABELS[self.format_source]})"))
        if self.content:
            rows.append(("Содержимое", self.content))
        elif not self.is_archive and self.size:
            rows.append(("Содержимое", "нет распознанной сигнатуры файла"))
        if self.extension:
            rows.append(("Расширение", self.extension))
        if self.volume > 1:
            rows.append(("Volume", f"часть {self.volume} из многотомного набора"))
        if self.tool:
            rows.append(
                ("Требуется", f"{self.tool}: "
                          + ("установлен" if self.tool_installed else "НЕ установлен"))
            )
        return rows


@dataclass
class Problem:
    """A failure, described well enough to act on."""

    kind: str = "failed"
    title: str = "LinRAR"
    headline: str = "Не удалось открыть файл."
    explanation: str = ""
    facts: list[tuple[str, str]] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    details: str = ""
    actions: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        """The whole report as plain text, for the clipboard and the terminal."""
        out = [self.headline, ""]
        if self.explanation:
            out += [self.explanation, ""]
        if self.facts:
            width = max(len(name) for name, _ in self.facts)
            out += [f"  {name:<{width}}  {value}" for name, value in self.facts]
            out.append("")
        if self.suggestions:
            out.append("Что вы можете сделать:")
            out += [f"  - {line}" for line in self.suggestions]
            out.append("")
        if self.details:
            out += ["Технические подробности:", self.details]
        return "\n".join(out).strip() + "\n"


_KIND_LABELS = {
    "file": "обычный файл",
    "directory": "папка",
    "socket": "сокет (не файл)",
    "fifo": "именованный канал (не файл)",
    "block": "блочное устройство",
    "char": "символьное устройство",
    "missing": "отсутствует",
    "unknown": "неизвестно",
}

_SOURCE_LABELS = {
    "content": "по содержимому",
    "sfx": "самораспаковывающийся архив",
    "name": "только по имени",
    "": "не распознано",
}


# ----------------------------------------------------------------------
# inspection
# ----------------------------------------------------------------------


def inspect_path(path: str) -> FileFacts:
    """Learn everything cheap about *path*.  Never raises."""
    path = os.path.abspath(os.path.expanduser(path))
    facts = FileFacts(path=path, extension=os.path.splitext(path)[1].lower())

    try:
        link_stat = os.lstat(path)
    except OSError as exc:
        facts.error = str(exc)
        # ENOENT is the ordinary case; anything else (a dead mount, a
        # permission wall on the parent) still leaves us with a name to show.
        return facts

    facts.exists = True
    if stat_module.S_ISLNK(link_stat.st_mode):
        try:
            facts.link_target = os.readlink(path)
        except OSError:
            facts.link_target = "?"
        facts.broken_link = not os.path.exists(path)

    try:
        info = os.stat(path)
    except OSError as exc:
        facts.error = str(exc)
        facts.kind = "symlink" if facts.link_target else "unknown"
        return facts

    mode = info.st_mode
    facts.kind = (
        "directory" if stat_module.S_ISDIR(mode)
        else "file" if stat_module.S_ISREG(mode)
        else "socket" if stat_module.S_ISSOCK(mode)
        else "fifo" if stat_module.S_ISFIFO(mode)
        else "block" if stat_module.S_ISBLK(mode)
        else "char" if stat_module.S_ISCHR(mode)
        else "unknown"
    )
    facts.size = info.st_size
    facts.readable = os.access(path, os.R_OK)
    try:
        facts.mtime = datetime.fromtimestamp(info.st_mtime)
    except (OverflowError, OSError, ValueError):
        facts.mtime = None

    if facts.kind != "file":
        return facts

    try:
        with open(path, "rb") as handle:
            facts.magic = handle.read(_DUMP_BYTES)
    except OSError as exc:
        facts.error = str(exc)
        return facts

    if facts.readable:
        facts.format, facts.format_source = detect_format_source(path)
    # Worked out even when a format was found, unless the format was proven by
    # the contents: that is what tells a real archive from a renamed one.
    if not facts.confirmed:
        facts.content = _identify_content(facts.magic)

    facts.volume = volume_number(path)
    if facts.volume > 1:
        facts.first_volume = first_volume(path)

    facts.tool, facts.package, facts.tool_installed = REGISTRY.requirement(
        facts.format
    )
    return facts


def _identify_content(magic: bytes) -> str:
    """A readable name for what the leading bytes look like."""
    if not magic:
        return "пустой файл"
    for signature, label in _CONTENT_SIGNATURES:
        if magic.startswith(signature):
            return label
    if _looks_like_text(magic):
        return "обычный текст"
    return ""


def _looks_like_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        # A cut multi-byte character at the end of the window is not binary.
        try:
            data[:-3].decode("utf-8")
        except UnicodeDecodeError:
            return False
    printable = sum(1 for byte in data if byte in (9, 10, 13) or 32 <= byte < 127)
    return bool(data) and printable / len(data) > 0.85


def hexdump(data: bytes, limit: int = _DUMP_BYTES) -> str:
    """A classic offset / hex / ASCII dump of the first bytes of a file."""
    lines = []
    for offset in range(0, min(len(data), limit), 16):
        chunk = data[offset : offset + 16]
        hex_part = " ".join(f"{byte:02X}" for byte in chunk).ljust(47)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{offset:08X}  {hex_part}  {text}")
    return "\n".join(lines) or "(файл пуст)"


# ----------------------------------------------------------------------
# turning facts into a report
# ----------------------------------------------------------------------


def describe(path: str, error: Optional[BaseException] = None) -> Problem:
    """Explain why *path* could not be opened as an archive.

    *error* is whatever the backend raised, if it got that far; the facts about
    the file are gathered either way, because the tool's own message is usually
    the least informative part of the answer.
    """
    facts = inspect_path(path)
    problem = _structural_problem(facts)
    if problem is None:
        problem = _archive_problem(facts, error)
    problem.facts = facts.rows()
    problem.details = _details(facts, error)
    return problem


def _structural_problem(facts: FileFacts) -> Optional[Problem]:
    """Everything that is wrong before the format even matters."""
    name = os.path.basename(facts.path)

    if not facts.exists:
        return Problem(
            kind="missing",
            title="Файл не найден",
            headline=f"Здесь нет файла с именем '{name}'.",
            explanation=(
                "Возможно, он был перемещён, переименован или удалён с момента "
                "последнего просмотра папки, или диск, на котором он находится, "
                "больше не подключён."
            ),
            suggestions=[
                "Перечитайте папку (F5), чтобы увидеть, что там на самом деле.",
                "Проверьте, что папка в строке адресов — та, которую вы ожидаете.",
                "Если файл на съёмном или сетевом диске, убедитесь, что он всё ещё "
                "подключён.",
            ],
            actions=[ACTION_PARENT, ACTION_RETRY],
        )

    if facts.broken_link:
        return Problem(
            kind="broken-link",
            title="Битая ссылка",
            headline=f"'{name}' — это ссылка, которая никуда не ведёт.",
            explanation=(
                f"Ссылка ведёт на '{facts.link_target}', но там ничего нет. "
                "То, на что она указывала, было перемещено или "
                "удалено."
            ),
            suggestions=[
                "Откройте напрямую файл, на который должна была указывать ссылка.",
                "Удалите ссылку, если она больше не нужна.",
            ],
            actions=[ACTION_PARENT],
        )

    if facts.kind == "directory":
        return Problem(
            kind="directory",
            title="Это папка",
            headline=f"'{name}' — это папка, а не архив.",
            explanation=(
                "LinRAR просматривает папки, а не открывает их: нажмите Enter "
                "или дважды щёлкните, чтобы войти внутрь."
            ),
            suggestions=[
                "Выберите папку и нажмите Добавить (Alt+A), чтобы заархивировать её.",
            ],
            actions=[],
        )

    if facts.kind not in ("file", "symlink"):
        return Problem(
            kind="not-a-file",
            title="Не файл",
            headline=f"'{name}' — это {_KIND_LABELS.get(facts.kind, facts.kind)}.",
            explanation=(
                "Это не обычный файл, поэтому в нём нечего читать как архив. "
                "Устройства, сокеты и каналы только выглядят как файлы в списке."
                ""
            ),
            suggestions=["Выберите обычный файл."],
            actions=[ACTION_PARENT],
        )

    if not facts.readable:
        owner = ""
        try:
            import pwd

            owner = pwd.getpwuid(os.stat(facts.path).st_uid).pw_name
        except Exception:  # pragma: no cover - a numeric uid is fine too
            owner = ""
        return Problem(
            kind="permission",
            title="Отказано в доступе",
            headline=f"У вас нет прав на чтение '{name}'.",
            explanation=(
                "Файл существует, но его права не позволяют этому пользователю "
                "открыть его"
                + (f"; он принадлежит {owner}." if owner else ".")
            ),
            suggestions=[
                "Попросите доступ у владельца файла или администратора.",
                f"Из терминала:  sudo chmod +r {facts.path}",
            ],
            actions=[ACTION_PARENT],
        )

    if facts.size == 0:
        return Problem(
            kind="empty",
            title="Пустой файл",
            headline=f"'{name}' пуст.",
            explanation=(
                "Файл имеет нулевую длину, поэтому в нём вообще ничего нет. "
                "Обычно это означает, что загрузка или копирование было "
                "прервано до получения данных."
            ),
            suggestions=[
                "Скачайте или скопируйте файл заново.",
                "Проверьте, есть ли свободное место на диске, на который он записан.",
            ],
            actions=[ACTION_PARENT],
        )
    return None


def _archive_problem(
    facts: FileFacts, error: Optional[BaseException]
) -> Problem:
    """The file is readable and has content, so what is wrong with it?"""
    name = os.path.basename(facts.path)

    # A part of a volume set, opened on its own.
    if facts.volume > 1 and (error is not None or not facts.is_archive):
        target = os.path.basename(facts.first_volume) if facts.first_volume else ""
        return Problem(
            kind="volume",
            title="Часть многотомного архива",
            headline=f"'{name}' — часть {facts.volume} разделённого архива.",
            explanation=(
                "Разделённый архив открывается через его первый том, который "
                "содержит индекс всего набора. Остальные части содержат "
                "только данные и не могут быть открыты самостоятельно."
                + (f"\n\nПервый том — '{target}', в той же папке."
                   if target else
                   "\n\nПервого тома нет в этой папке, поэтому набор "
                   "неполон.")
            ),
            suggestions=(
                [f"Откройте вместо него '{target}'."] if target else
                ["Найдите первый том набора и откройте его.",
                 "Каждая часть набора должна быть в одной папке."]
            ),
            actions=([ACTION_FIRST_VOLUME] if facts.first_volume else [])
            + [ACTION_PARENT],
        )

    # A format we know, but the program that reads it is not installed.
    if facts.missing_tool:
        return Problem(
            kind="no-tool",
            title="Отсутствует инструмент",
            headline=(
                f"'{name}' — это {_article(facts.format.label)} архив, но команда "
                f"'{facts.tool}' для его открытия не установлена."
            ),
            explanation=(
                "LinRAR использует стандартные инструменты Linux для архивов, а не "
                f"реализует их заново, поэтому для архивов {facts.format.label} требуется "
                f"присутствие '{facts.tool}'. Всё остальное с файлом в порядке."
                ""
            ),
            suggestions=[
                "Откройте менеджер зависимостей и установите его: LinRAR знает "
                "имя пакета для вашего дистрибутива.",
                f"Или установите вручную:  sudo apt install {facts.package}",
            ],
            actions=[ACTION_DEPENDENCIES],
        )

    # Not an archive at all: either nothing matched, or the name promised one
    # format while the bytes plainly say something else.
    if not facts.is_archive or facts.mislabelled:
        what = facts.content or "не в любом из форматов, которые распознаёт LinRAR"
        misleading = (
            facts.named_like_archive
            and facts.extension
            and facts.content
        )
        explanation = (
            f"LinRAR прочитал начало файла, и это {what}. "
            if facts.content
            else "LinRAR прочитал начало файла и не нашёл в нём сигнатуры архива: "
                 "ни RAR, ни ZIP, ни 7z, ни tar, ни gzip и ни одного из других "
                 "известных ему форматов. "
        )
        if misleading:
            explanation += (
                f"Имя заканчивается на '{facts.extension}', но содержимое не "
                "совпадает, поэтому файл был переименован, является совсем другим "
                "типом файла или был повреждён при передаче."
            )
        else:
            explanation += (
                "Архивы определяются по содержимому, а не по именам, поэтому "
                "переименование файла не поможет."
            )
        suggestions = ["Откройте его приложением, которое обычно его обрабатывает."]
        if facts.content == "обычный текст" or (
            facts.content or "").startswith(("HTML", "XML")):
            suggestions.insert(
                0,
                "Посмотрите его внутри LinRAR, чтобы увидеть, что это на самом деле: "
                "неудачная загрузка часто оказывается страницей ошибки, сохранённой под правильным именем.",
            )
        suggestions.append(
            "Если это должен быть архив, скачайте или скопируйте его заново: "
            "оборванная передача выглядит именно так."
        )
        return Problem(
            kind="not-archive",
            title="Не архив",
            headline=f"'{name}' — не архив, который может открыть LinRAR.",
            explanation=explanation,
            suggestions=suggestions,
            actions=[ACTION_VIEW, ACTION_OPEN_EXTERNAL],
        )

    # It is an archive, of a format we can read, and it still failed.
    return _backend_failure(facts, error)


def _backend_failure(facts: FileFacts, error: Optional[BaseException]) -> Problem:
    name = os.path.basename(facts.path)
    message = getattr(error, "message", None) or (str(error) if error else "")

    if isinstance(error, PasswordRequired):
        return Problem(
            kind="password",
            title="Требуется пароль",
            headline=f"'{name}' зашифрован.",
            explanation=(
                "Имена файлов в архиве тоже зашифрованы, поэтому ничего в нём "
                "нельзя отобразить, пока не будет введён правильный пароль."
            ),
            suggestions=[
                "Введите пароль, когда LinRAR его запросит.",
                "Пароли чувствительны к регистру, и неверный неразличим для "
                "инструмента от повреждённого архива."
            ],
            actions=[],
        )

    truncated = facts.format_source == "content" and facts.size < 128
    explanation = (
        f"Файл начинается как {_article(facts.format.label)} архив, поэтому он "
        "является правильным типом файла, но его чтение не удалось."
    )
    if truncated:
        explanation += (
            " При этом всего "
            f"{facts.size} байт — слишком короток, чтобы быть полным: "
            "передача, которая его создала, вероятно, остановилась раньше."
        )
    if message:
        explanation += f"\n\nИнструмент сообщил:\n{message.strip()}"

    suggestions = [
        "Проверьте архив (Alt+T), чтобы узнать, сколько его можно прочитать.",
        "Если в нём есть запись восстановления, Восстановить (Alt+R) может восстановить его.",
        "Скачайте или скопируйте архив заново: так выглядит обрезанная или "
        "повреждённая передача.",
    ]
    if facts.volume:
        suggestions.insert(
            0, "Проверьте, что все тома набора присутствуют в этой папке."
        )
    return Problem(
        kind="damaged",
        title="Архив не удалось прочитать",
        headline=f"'{name}' не удалось прочитать.",
        explanation=explanation,
        suggestions=suggestions,
        actions=[ACTION_REPAIR] if facts.format in (
            ArchiveFormat.RAR5, ArchiveFormat.RAR4
        ) else [],
    )


def _details(facts: FileFacts, error: Optional[BaseException]) -> str:
    """The technical block: exactly what LinRAR saw, for a bug report."""
    lines = [f"путь        {facts.path}"]
    lines.append(f"тип        {facts.kind}")
    lines.append(f"размер      {facts.size} байт")
    lines.append(f"читаем     {facts.readable}")
    if facts.link_target:
        lines.append(f"ссылка    -> {facts.link_target}")
    lines.append(
        f"определён   {facts.format.name} "
        f"({_SOURCE_LABELS[facts.format_source]})"
    )
    if facts.content:
        lines.append(f"содержимое  {facts.content}")
    if facts.volume:
        lines.append(f"том         часть {facts.volume}")
    if facts.tool:
        lines.append(
            f"инструмент   {facts.tool} "
            f"({'найден' if facts.tool_installed else 'не найден'})"
        )
    if facts.error:
        lines.append(f"ошибка ОС  {facts.error}")
    if error is not None:
        lines.append(f"исключение {type(error).__name__}")
        code = getattr(error, "code", None)
        if code is not None and code != -1:
            lines.append(f"код выхода {code}")
        message = getattr(error, "message", None) or str(error)
        if message:
            lines.append("сообщение  " + message.strip().replace("\n", "\n            "))
        output = getattr(error, "output", "")
        if output:
            tail = output.strip().splitlines()[-20:]
            lines.append("вывод       " + "\n            ".join(tail))
    if facts.magic:
        lines.append("")
        lines.append("первые байты:")
        lines.append(hexdump(facts.magic))
    lines.append("")
    lines.append("инструменты:")
    lines.append("  " + REGISTRY.describe_tools().replace("\n", "\n  "))
    return "\n".join(lines)


def _article(label: str) -> str:
    return ("an " if label[:1].upper() in "AEIOU78" else "a ") + label


# ----------------------------------------------------------------------
# the other two things that fail to open
# ----------------------------------------------------------------------


def describe_folder(path: str) -> Problem:
    """Why a folder could not be listed."""
    facts = inspect_path(path)
    name = os.path.basename(path.rstrip("/")) or path
    nearest = nearest_existing(path)

    if not facts.exists:
        return Problem(
            kind="missing",
            title="Папка не найдена",
            headline=f"Папка '{name}' больше не существует.",
            explanation=(
                f"По адресу {path} больше ничего нет. Возможно, она была переименована или "
                "удалена, или она может быть на диске, который больше не подключён."
                + (f"\n\nБлижайшая существующая папка — {nearest}."
                   if nearest else "")
            ),
            facts=facts.rows(),
            suggestions=(
                [f"Перейдите в {nearest} вместо этого."] if nearest else []
            ) + ["Проверьте, подключён ли диск."],
            actions=[ACTION_PARENT] if nearest else [],
            details=_details(facts, None),
        )

    if facts.kind != "directory":
        return Problem(
            kind="not-a-folder",
            title="Не папка",
            headline=f"'{name}' — не папка.",
            explanation=(
                f"Это {_KIND_LABELS.get(facts.kind, facts.kind)}, поэтому в нём "
                "нечего отображать."
            ),
            facts=facts.rows(),
            suggestions=["Откройте вместо этого его родительскую папку."],
            actions=[ACTION_PARENT],
            details=_details(facts, None),
        )

    return Problem(
        kind="permission",
        title="Отказано в доступе",
        headline=f"У вас нет прав на открытие '{name}'.",
        explanation=(
            "Папка существует, но этот пользователь может не иметь прав на её просмотр. Для открытия "
            "папки нужны права на чтение и выполнение."
        ),
        facts=facts.rows(),
        suggestions=[
            "Попросите администратора о доступе к папке.",
            f"Из терминала:  ls -ld {path}   показывает, кому она принадлежит.",
        ] + ([f"Перейдите в {nearest} вместо этого."] if nearest else []),
        actions=[ACTION_PARENT] if nearest else [],
        details=_details(facts, None),
    )


def describe_no_handler(path: str) -> Problem:
    """No desktop application claimed a file LinRAR was asked to open."""
    facts = inspect_path(path)
    name = os.path.basename(path)
    what = facts.content or "неизвестного типа"
    return Problem(
        kind="no-handler",
        title="Ничего не открыло его",
        headline=f"В этой системе ничего не открывает '{name}'.",
        explanation=(
            f"LinRAR передал файл рабочему столу, в котором нет зарегистрированного "
            f"приложения для него. Сам файл в порядке: это {what}"
            + (f", размером {format_size_short(facts.size)}." if facts.size
               else ".")
            + "\n\nЭто также происходит, когда не запущена сеансовая сессия рабочего "
            "стола, например при простом SSH-подключении."
        ),
        facts=facts.rows(),
        suggestions=[
            "Посмотрите его внутри LinRAR, который показывает текст и hex-дамп "
            "для всего остального.",
            "Установите приложение, которое обрабатывает такой тип файлов, и "
            "попробуйте снова.",
            "Назначение приложения по умолчанию для него в файловом менеджере рабочего стола.",
        ],
        actions=[ACTION_VIEW],
        details=_details(facts, None),
    )


def nearest_existing(path: str) -> str:
    """The closest ancestor of *path* that exists and can be listed."""
    probe = os.path.abspath(os.path.expanduser(path))
    seen = set()
    while probe and probe not in seen:
        seen.add(probe)
        if os.path.isdir(probe) and os.access(probe, os.R_OK | os.X_OK):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    home = os.path.expanduser("~")
    return home if os.path.isdir(home) else "/"


def summarise(path: str, error: Optional[BaseException] = None) -> str:
    """The whole report as text: what the command line prints."""
    return describe(path, error).as_text()


__all__ = [
    "ACTION_DEPENDENCIES",
    "ACTION_FIRST_VOLUME",
    "ACTION_OPEN_EXTERNAL",
    "ACTION_PARENT",
    "ACTION_REPAIR",
    "ACTION_RETRY",
    "ACTION_VIEW",
    "FileFacts",
    "Problem",
    "describe",
    "describe_folder",
    "describe_no_handler",
    "hexdump",
    "inspect_path",
    "nearest_existing",
    "summarise",
]
