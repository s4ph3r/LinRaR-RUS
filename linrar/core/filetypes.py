"""What a file is, and what LinRAR can usefully do with it.

LinRAR is an archive manager, but it spends a great deal of its time looking at
files that are not archives: members waiting to be viewed, the contents of the
folder being browsed, the thing somebody double-clicked that turned out to be a
spreadsheet.  Answering "what is this?" in one place means the file list, the
viewer and the error messages all give the same answer.

Three questions get asked, and they are not the same question:

**What is it called?**  The extension, which is cheap, works on a name alone
(so it works for a member of an archive that has not been unpacked yet), and is
what the *Type* column shows.

**What is it really?**  The leading bytes.  A ``.txt`` holding a PNG is a PNG,
and the viewer must not print it as text.

**What should happen when it is opened?**  Not the same as either.  A ``.docx``
*is* a ZIP archive, genuinely, byte for byte, but somebody who double-clicks
one wants their word processor, not a listing of ``word/document.xml``.  That
distinction is :data:`DOCUMENT_CONTAINERS`, and it is why LinRAR can open a
``.docx`` as an archive when asked to and still hand it to LibreOffice when
not.

The document readers below turn OOXML, OpenDocument and EPUB into plain text
with nothing but the standard library, so the viewer can show what a document
*says* rather than a hex dump of the ZIP it happens to be stored in.  They are
deliberately forgiving: a document that cannot be read gives back nothing and
the viewer falls through to its next option, because a viewer that raises is
worse than one that shows a hex dump.
"""

from __future__ import annotations

import enum
import functools
import html
import os
import re
import zipfile
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

#: Never read more than this from a document being previewed.  A viewer is not
#: an unpacker: the point is to show what the thing is, and a hundred pages of
#: text is already more than anybody reads in a preview pane.
MAX_DOCUMENT_BYTES = 32 * 1024 * 1024
MAX_TEXT_CHARS = 2 * 1024 * 1024


class Kind(enum.Enum):
    """What sort of thing a file is, from the viewer's point of view."""

    TEXT = "text"
    IMAGE = "image"
    DOCUMENT = "document"       # readable as text once unwrapped
    PDF = "pdf"
    ARCHIVE = "archive"
    AUDIO = "audio"
    VIDEO = "video"
    FONT = "font"
    EXECUTABLE = "executable"
    DATA = "data"               # known, but nothing useful to show inline
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class FileType:
    """The answer to "what is this file?"."""

    kind: Kind
    #: What a person would call it: "Word document", "Изображение PNG".
    label: str
    #: How the answer was reached: ``content``, ``name`` or ``""``.
    source: str = ""

    @property
    def viewable_as_text(self) -> bool:
        return self.kind in (Kind.TEXT, Kind.DOCUMENT)


# --------------------------------------------------------------- extensions
#
# Grouped by what they are rather than alphabetically, because that is how the
# table gets maintained: a new image format goes next to the other images.

_TEXT = {
    "txt": "Текст", "text": "Текст", "log": "Журнал", "md": "Markdown",
    "markdown": "Markdown", "rst": "reStructuredText", "adoc": "AsciiDoc",
    "asciidoc": "AsciiDoc", "org": "Документ Org", "tex": "LaTeX",
    "bib": "BibTeX", "nfo": "Справка", "diz": "Описание", "readme": "Readme",
    "csv": "Таблица CSV", "tsv": "Таблица TSV", "json": "JSON", "jsonl": "Строки JSON",
    "yaml": "YAML", "yml": "YAML", "toml": "TOML", "ini": "Конфигурация",
    "cfg": "Конфигурация", "conf": "Конфигурация", "properties": "Свойства",
    "env": "Файл окружения", "desktop": "Запись рабочего стола", "service": "Юнит systemd",
    "xml": "XML", "xsd": "Схема XML", "xsl": "Стиль XSL", "dtd": "DTD",
    "svg": "Изображение SVG", "html": "Страница HTML", "htm": "Страница HTML",
    "xhtml": "Страница HTML", "css": "Стиль", "scss": "Стиль Sass",
    "less": "Стиль Less",
    "js": "JavaScript", "mjs": "JavaScript", "cjs": "JavaScript",
    "ts": "TypeScript", "tsx": "TypeScript", "jsx": "JavaScript",
    "py": "Python", "pyi": "Заглушка Python", "rb": "Ruby", "pl": "Perl",
    "pm": "Модуль Perl", "php": "PHP", "lua": "Lua", "tcl": "Tcl",
    "sh": "Скрипт Shell", "bash": "Скрипт Shell", "zsh": "Скрипт Shell",
    "fish": "Скрипт Fish", "ps1": "Скрипт PowerShell", "bat": "Пакетный файл",
    "cmd": "Пакетный файл", "awk": "Скрипт AWK", "sed": "Скрипт sed",
    "c": "Исходник C", "h": "Заголовок C", "cpp": "Исходник C++", "cc": "Исходник C++",
    "cxx": "Исходник C++", "hpp": "Заголовок C++", "hh": "Заголовок C++",
    "cs": "Исходник C#", "java": "Исходник Java", "kt": "Исходник Kotlin",
    "kts": "Скрипт Kotlin", "scala": "Исходник Scala", "go": "Исходник Go",
    "rs": "Исходник Rust", "swift": "Исходник Swift", "m": "Исходник Objective-C",
    "mm": "Исходник Objective-C++", "dart": "Исходник Dart", "hs": "Исходник Haskell",
    "ml": "Исходник OCaml", "ex": "Исходник Elixir", "exs": "Скрипт Elixir",
    "erl": "Исходник Erlang", "clj": "Исходник Clojure", "lisp": "Исходник Lisp",
    "el": "Emacs Lisp", "vim": "Скрипт Vim", "r": "Скрипт R",
    "jl": "Исходник Julia", "nim": "Исходник Nim", "zig": "Исходник Zig",
    "v": "Исходник V", "f90": "Исходник Fortran", "pas": "Исходник Pascal",
    "asm": "Ассемблер", "s": "Ассемблер", "sql": "SQL", "graphql": "GraphQL",
    "proto": "Протокольный буфер", "patch": "Патч", "diff": "Разница",
    "gitignore": "Список игнорирования Git", "dockerfile": "Dockerfile",
    "makefile": "Makefile", "mk": "Makefile", "cmake": "Скрипт CMake",
    "gradle": "Скрипт Gradle", "srt": "Субтитры", "vtt": "Субтитры",
    "ass": "Субтитры", "sub": "Субтитры", "m3u": "Плейлист",
    "m3u8": "Плейлист", "pls": "Плейлист", "vcf": "Визитка",
    "ics": "Календарь", "reg": "Экспорт реестра", "pem": "Сертификат PEM",
    "crt": "Сертификат", "csr": "Запрос сертификата", "pub": "Открытый ключ",
}

_IMAGES = {
    "png": "Изображение PNG", "jpg": "Изображение JPEG", "jpeg": "Изображение JPEG",
    "jpe": "Изображение JPEG", "jfif": "Изображение JPEG", "gif": "Изображение GIF",
    "bmp": "Растровое изображение", "webp": "Изображение WebP", "tif": "Изображение TIFF",
    "tiff": "Изображение TIFF", "ico": "Значок", "cur": "Курсор",
    "ppm": "Изображение Netpbm", "pgm": "Изображение Netpbm", "pbm": "Изображение Netpbm",
    "pnm": "Изображение Netpbm", "xpm": "Изображение XPM", "xbm": "Изображение XBM",
    "tga": "Изображение Targa", "avif": "Изображение AVIF", "heic": "Изображение HEIF",
    "heif": "Изображение HEIF", "jxl": "Изображение JPEG XL", "psd": "Изображение Photoshop",
    "xcf": "Изображение GIMP", "kra": "Изображение Krita", "raw": "Camera raw изображение",
    "cr2": "Canon raw изображение", "nef": "Nikon raw изображение", "arw": "Sony raw изображение",
    "dng": "Цифровой негатив",
}

#: ZIP containers that are documents first and archives second.  LinRAR will
#: open any of them as an archive when asked, and never does so by accident:
#: double-clicking one hands it to whatever the desktop opens it with.
DOCUMENT_CONTAINERS: Dict[str, str] = {
    "docx": "Документ Word", "docm": "Документ Word (макросы)",
    "dotx": "Шаблон Word", "dotm": "Шаблон Word (макросы)",
    "xlsx": "Книга Excel", "xlsm": "Книга Excel (макросы)",
    "xltx": "Шаблон Excel", "xltm": "Шаблон Excel (макросы)",
    "pptx": "Презентация PowerPoint", "pptm": "Презентация PowerPoint (макросы)",
    "potx": "Шаблон PowerPoint", "ppsx": "Показ слайдов PowerPoint",
    "ppsm": "Показ слайдов PowerPoint (макросы)",
    "vsdx": "Диаграмма Visio", "vssx": "Трафарет Visio",
    "odt": "Документ OpenDocument", "ott": "Шаблон документа OpenDocument",
    "ods": "Таблица OpenDocument", "ots": "Шаблон таблицы OpenDocument",
    "odp": "Презентация OpenDocument", "otp": "Шаблон презентации OpenDocument",
    "odg": "Диаграмма OpenDocument", "odf": "Формула OpenDocument",
    "odb": "База данных OpenDocument",
    "epub": "Книга EPUB", "fb2z": "Архив FictionBook",
    "sxw": "Документ OpenOffice", "sxc": "Таблица OpenOffice",
    "sxi": "Презентация OpenOffice",
    "kra": "Изображение Krita", "ora": "Изображение OpenRaster",
    "xmind": "Карта XMind", "mmap": "Карта MindManager",
    "scrivx": "Проект Scrivener",
}

_DOCUMENTS = {
    "pdf": "Документ PDF",
    "doc": "Документ Word (старый)", "dot": "Шаблон Word (старый)",
    "xls": "Книга Excel (старая)", "xlt": "Шаблон Excel (старый)",
    "ppt": "Презентация PowerPoint (старая)", "pps": "Показ PowerPoint (старый)",
    "rtf": "Форматированный текст", "wpd": "Документ WordPerfect",
    "pages": "Документ Pages", "numbers": "Таблица Numbers",
    "key": "Презентация Keynote", "mobi": "Книга Mobipocket",
    "azw": "Книга Kindle", "azw3": "Книга Kindle", "djvu": "Документ DjVu",
    "fb2": "FictionBook", "chm": "Скомпилированная справка",
}

_AUDIO = {
    "mp3": "Аудио MP3", "flac": "Аудио FLAC", "wav": "Аудио WAV",
    "ogg": "Аудио Ogg", "oga": "Аудио Ogg", "opus": "Аудио Opus",
    "aac": "Аудио AAC", "m4a": "Аудио MPEG-4", "wma": "Аудио Windows Media",
    "aiff": "Аудио AIFF", "aif": "Аудио AIFF", "ape": "Аудио Monkey's",
    "wv": "Аудио WavPack", "mid": "MIDI", "midi": "MIDI", "mod": "Модуль трекера",
    "xm": "Модуль трекера", "it": "Модуль трекера", "s3m": "Модуль трекера",
}

_VIDEO = {
    "mp4": "Видео MPEG-4", "m4v": "Видео MPEG-4", "mkv": "Видео Matroska",
    "webm": "Видео WebM", "avi": "Видео AVI", "mov": "Видео QuickTime",
    "wmv": "Видео Windows Media", "flv": "Видео Flash", "mpg": "Видео MPEG",
    "mpeg": "Видео MPEG", "mts": "Видео AVCHD", "m2ts": "Видео AVCHD",
    "ts": "Поток MPEG", "ogv": "Видео Ogg", "3gp": "Видео 3GPP",
    "vob": "Видео DVD", "rm": "RealMedia", "rmvb": "RealMedia",
}

_FONTS = {
    "ttf": "Шрифт TrueType", "otf": "Шрифт OpenType", "woff": "Веб-шрифт",
    "woff2": "Веб-шрифт", "eot": "Встроенный шрифт", "pfb": "Шрифт Type 1",
    "pfm": "Метрики шрифта Type 1", "bdf": "Растровый шрифт", "pcf": "Растровый шрифт",
}

_EXECUTABLES = {
    "exe": "Программа Windows", "dll": "Библиотека Windows", "msi": "Установщик Windows",
    "so": "Разделяемая библиотека", "o": "Объектный файл", "ko": "Модуль ядра",
    "dylib": "Библиотека macOS", "class": "Класс Java", "pyc": "Скомпилированный Python",
    "pyo": "Скомпилированный Python", "elf": "Программа Linux", "bin": "Двоичный файл",
    "run": "Установщик", "appimage": "AppImage", "flatpak": "Пакет Flatpak",
    "wasm": "Модуль WebAssembly",
}

_DATA = {
    "db": "База данных", "sqlite": "База данных SQLite", "sqlite3": "База данных SQLite",
    "mdb": "База данных Access", "accdb": "База данных Access",
    "dat": "Файл данных", "bak": "Резервная копия", "tmp": "Временный файл",
    "swp": "Файл подкачки редактора", "lock": "Файл блокировки", "pid": "Идентификатор процесса",
    "iso": "Образ диска", "img": "Образ диска", "vmdk": "Виртуальный диск",
    "qcow2": "Виртуальный диск", "vdi": "Виртуальный диск", "torrent": "Торрент",
    "ics2": "Файл данных", "pak": "Игровые данные", "sav": "Сохранение игры",
    "npy": "Массив NumPy", "npz": "Архив NumPy", "parquet": "Таблица Parquet",
    "h5": "Данные HDF5", "hdf5": "Данные HDF5", "pickle": "Сериализация Python",
    "pkl": "Сериализация Python", "shp": "Shapefile", "gpx": "Трек GPS",
}

#: Archive extensions live in :mod:`linrar.core.registry`, which is where the
#: rest of the application asks about them.  This maps the ones worth naming in
#: the Type column; anything registry knows about but this does not still comes
#: back as an archive, just labelled generically.
_ARCHIVES = {
    "rar": "Архив RAR", "cbr": "Архив комиксов", "rev": "Том восстановления RAR",
    "zip": "Архив ZIP", "zipx": "Архив ZIP", "cbz": "Архив комиксов",
    "7z": "Архив 7-Zip", "cb7": "Архив комиксов",
    "tar": "Архив TAR", "gz": "Архив GZip", "tgz": "Сжатый TAR",
    "bz2": "Архив BZip2", "tbz": "Сжатый TAR", "tbz2": "Сжатый TAR",
    "xz": "Архив XZ", "txz": "Сжатый TAR", "zst": "Архив Zstandard",
    "tzst": "Сжатый TAR", "lzma": "Архив LZMA", "lz": "Архив Lzip",
    "lz4": "Архив LZ4", "z": "Архив compress", "cab": "Архив Cabinet",
    "arj": "Архив ARJ", "lzh": "Архив LZH", "lha": "Архив LZH",
    "ace": "Архив ACE", "deb": "Пакет Debian", "rpm": "Пакет RPM",
    "apk": "Пакет Android", "jar": "Архив Java", "war": "Веб-архив Java",
    "whl": "Колесо Python", "xpi": "Дополнение Firefox", "crx": "Расширение Chrome",
    "nupkg": "Пакет NuGet", "vsix": "Расширение Visual Studio",
    "snap": "Пакет Snap", "squashfs": "Образ SquashFS", "sfs": "Образ SquashFS",
    "cpio": "Архив cpio", "ar": "Архив ar", "a": "Статическая библиотека",
    "wim": "Образ Windows", "swm": "Образ Windows", "esd": "Образ Windows",
    "dmg": "Образ диска Apple", "xar": "Архив xar", "pkg": "Пакет",
    "sfx": "Самораспаковывающийся архив", "vhd": "Виртуальный жёсткий диск",
    "vhdx": "Виртуальный жёсткий диск", "udeb": "Пакет Debian",
}

#: Names with no extension that are still perfectly recognisable.
_BY_NAME = {
    "makefile": (Kind.TEXT, "Makefile"),
    "gnumakefile": (Kind.TEXT, "Makefile"),
    "dockerfile": (Kind.TEXT, "Dockerfile"),
    "containerfile": (Kind.TEXT, "Dockerfile"),
    "readme": (Kind.TEXT, "Readme"),
    "license": (Kind.TEXT, "Licence"),
    "licence": (Kind.TEXT, "Licence"),
    "copying": (Kind.TEXT, "Licence"),
    "changelog": (Kind.TEXT, "Changelog"),
    "authors": (Kind.TEXT, "Authors"),
    "notice": (Kind.TEXT, "Notice"),
    "vagrantfile": (Kind.TEXT, "Vagrantfile"),
    "cmakelists.txt": (Kind.TEXT, "CMake script"),
    "pkgbuild": (Kind.TEXT, "Arch build script"),
    "core": (Kind.DATA, "Core dump"),
}


def _table() -> Dict[str, Tuple[Kind, str]]:
    """Every extension LinRAR knows, flattened once."""
    merged: Dict[str, Tuple[Kind, str]] = {}
    for group, kind in (
        (_TEXT, Kind.TEXT),
        (_IMAGES, Kind.IMAGE),
        (DOCUMENT_CONTAINERS, Kind.DOCUMENT),
        (_DOCUMENTS, Kind.DOCUMENT),
        (_AUDIO, Kind.AUDIO),
        (_VIDEO, Kind.VIDEO),
        (_FONTS, Kind.FONT),
        (_EXECUTABLES, Kind.EXECUTABLE),
        (_DATA, Kind.DATA),
        (_ARCHIVES, Kind.ARCHIVE),
    ):
        for extension, label in group.items():
            # Earlier groups win: ".svg" is text LinRAR can show, not an image
            # it would have to rasterise, and ".kra" is a document container
            # before it is an image.
            merged.setdefault(extension, (kind, label))
    return merged


EXTENSIONS: Dict[str, Tuple[Kind, str]] = _table()

#: PDF gets its own kind: it is a document, but not one that can be turned into
#: text without a dependency LinRAR does not have.
_PDF_KIND = Kind.PDF


# ---------------------------------------------------------------- signatures

_SIGNATURES: Tuple[Tuple[bytes, Kind, str], ...] = (
    (b"%PDF-", Kind.PDF, "Документ PDF"),
    (b"\x89PNG\r\n\x1a\n", Kind.IMAGE, "Изображение PNG"),
    (b"\xff\xd8\xff", Kind.IMAGE, "Изображение JPEG"),
    (b"GIF87a", Kind.IMAGE, "Изображение GIF"),
    (b"GIF89a", Kind.IMAGE, "Изображение GIF"),
    (b"BM", Kind.IMAGE, "Растровое изображение"),
    (b"II*\x00", Kind.IMAGE, "Изображение TIFF"),
    (b"MM\x00*", Kind.IMAGE, "Изображение TIFF"),
    (b"\x00\x00\x01\x00", Kind.IMAGE, "Значок"),
    (b"8BPS", Kind.IMAGE, "Изображение Photoshop"),
    (b"gimp xcf", Kind.IMAGE, "Изображение GIMP"),
    (b"\x7fELF", Kind.EXECUTABLE, "Программа или библиотека Linux"),
    (b"MZ", Kind.EXECUTABLE, "Программа Windows"),
    (b"\xca\xfe\xba\xbe", Kind.EXECUTABLE, "Класс Java"),
    (b"\x00asm", Kind.EXECUTABLE, "Модуль WebAssembly"),
    (b"SQLite format 3\x00", Kind.DATA, "База данных SQLite"),
    (b"OggS", Kind.AUDIO, "Медиа Ogg"),
    (b"fLaC", Kind.AUDIO, "Аудио FLAC"),
    (b"ID3", Kind.AUDIO, "Аудио MP3"),
    (b"MThd", Kind.AUDIO, "MIDI"),
    (b"\x1aE\xdf\xa3", Kind.VIDEO, "Видео Matroska или WebM"),
    (b"wOFF", Kind.FONT, "Веб-шрифт"),
    (b"wOF2", Kind.FONT, "Веб-шрифт"),
    (b"OTTO", Kind.FONT, "Шрифт OpenType"),
    (b"\x00\x01\x00\x00\x00", Kind.FONT, "Шрифт TrueType"),
    (b"{\\rtf", Kind.TEXT, "Форматированный документ"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", Kind.DOCUMENT,
     "Документ Office (старый)"),
    (b"%!PS", Kind.TEXT, "Документ PostScript"),
    (b"-----BEGIN ", Kind.TEXT, "Ключ или сертификат PEM"),
    (b"#!", Kind.TEXT, "Скрипт"),
)

#: Signatures a container shares with something else, resolved by looking
#: inside.  Every OOXML, OpenDocument and EPUB file is a ZIP.
_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


# --------------------------------------------------------------------- icons
#
# Which drawing stands for which file.  It lives here, next to the table that
# decides what a file *is*, so the icon in the list and the name in the Type
# column are always two views of the same answer.  The names are the ones
# linrar.ui.icons draws.

#: Extensions that have earned a drawing of their own.
_ICON_BY_EXTENSION: Dict[str, str] = {
    "docx": "file-word", "docm": "file-word", "dotx": "file-word",
    "dotm": "file-word", "doc": "file-word", "dot": "file-word",
    "rtf": "file-word", "wpd": "file-word", "pages": "file-word",
    "xlsx": "file-excel", "xlsm": "file-excel", "xltx": "file-excel",
    "xltm": "file-excel", "xls": "file-excel", "xlt": "file-excel",
    "csv": "file-excel", "tsv": "file-excel", "ods": "file-excel",
    "ots": "file-excel", "sxc": "file-excel", "numbers": "file-excel",
    "pptx": "file-powerpoint", "pptm": "file-powerpoint",
    "potx": "file-powerpoint", "ppsx": "file-powerpoint",
    "ppsm": "file-powerpoint", "ppt": "file-powerpoint",
    "pps": "file-powerpoint", "odp": "file-powerpoint",
    "otp": "file-powerpoint", "sxi": "file-powerpoint",
    "key": "file-powerpoint",
    "pdf": "file-pdf",
    "iso": "file-disc", "img": "file-disc", "udf": "file-disc",
    "dmg": "file-disc", "vhd": "file-disc", "vhdx": "file-disc",
    "vmdk": "file-disc", "qcow2": "file-disc", "vdi": "file-disc",
    "pem": "file-key", "crt": "file-key", "csr": "file-key",
    "pub": "file-key", "gpg": "file-key", "asc": "file-key",
    "kbx": "file-key", "keystore": "file-key", "jks": "file-key",
    # Text LinRAR can show, but a picture is what it is.
    "svg": "file-image", "xpm": "file-image", "xbm": "file-image",
}

#: What everything else gets, by what sort of thing it is.
_ICON_BY_KIND: Dict[Kind, str] = {
    Kind.TEXT: "file-text",
    Kind.IMAGE: "file-image",
    Kind.DOCUMENT: "file-document",
    Kind.PDF: "file-pdf",
    Kind.ARCHIVE: "archive-small",
    Kind.AUDIO: "file-audio",
    Kind.VIDEO: "file-video",
    Kind.FONT: "file-font",
    Kind.EXECUTABLE: "file-exec",
    Kind.DATA: "file-data",
    Kind.UNKNOWN: "file",
}

#: Source code and markup get the code drawing rather than the plain page:
#: they are text, but a folder of them reads far faster when they are not all
#: the same shape as the README beside them.
_CODE_EXTENSIONS = frozenset({
    "py", "pyi", "rb", "pl", "pm", "php", "lua", "tcl", "sh", "bash", "zsh",
    "fish", "ps1", "bat", "cmd", "awk", "sed", "c", "h", "cpp", "cc", "cxx",
    "hpp", "hh", "cs", "java", "kt", "kts", "scala", "go", "rs", "swift",
    "m", "mm", "dart", "hs", "ml", "ex", "exs", "erl", "clj", "lisp", "el",
    "vim", "r", "jl", "nim", "zig", "v", "f90", "pas", "asm", "s", "sql",
    "graphql", "proto", "js", "mjs", "cjs", "ts", "tsx", "jsx", "html",
    "htm", "xhtml", "css", "scss", "less", "xml", "xsd", "xsl", "dtd",
    "json", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "conf", "diff",
    "patch", "makefile", "mk", "cmake", "gradle", "dockerfile", "desktop",
    "service", "properties", "env",
})


#: Names that stand for themselves rather than for an extension.
_BARE_CODE_NAMES = frozenset({
    "makefile", "dockerfile", "gnumakefile", "cmakelists.txt",
    "vagrantfile", "pkgbuild",
})


@functools.lru_cache(maxsize=16384)
def icon_for(name: str, kind: Optional[Kind] = None) -> str:
    """The icon that stands for *name*.  Never touches the disk.

    Cached because the file list asks once per row per repaint and the answer
    depends on nothing but the two arguments; a folder is overwhelmingly made
    of files sharing a handful of extensions, so the cache hits almost every
    time after the first screenful.
    """
    base = os.path.basename(name.rstrip("/")).lower()
    extension = extension_of(base)
    if extension in _ICON_BY_EXTENSION:
        return _ICON_BY_EXTENSION[extension]
    if extension in _CODE_EXTENSIONS or base in _BARE_CODE_NAMES:
        return "file-code"
    if kind is None:
        kind = by_name(name).kind
    return _ICON_BY_KIND.get(kind, "file")


@functools.lru_cache(maxsize=16384)
def extension_of(name: str) -> str:
    """The extension of *name*, lowercased, without the dot."""
    return os.path.splitext(name.strip())[1].lstrip(".").lower()


@functools.lru_cache(maxsize=16384)
def by_name(name: str) -> FileType:
    """What the name says this is.  Never touches the disk.

    :class:`FileType` is frozen, so handing the same instance to several
    callers is safe, and the answer for a given name never changes.
    """
    base = os.path.basename(name.rstrip("/")).lower()
    if base in _BY_NAME:
        kind, label = _BY_NAME[base]
        return FileType(kind, label, "name")
    extension = extension_of(base)
    if extension == "pdf":
        return FileType(_PDF_KIND, "Документ PDF", "name")
    if extension in EXTENSIONS:
        kind, label = EXTENSIONS[extension]
        return FileType(kind, label, "name")
    if extension:
        return FileType(Kind.UNKNOWN, f"{extension.upper()}-файл", "name")
    return FileType(Kind.UNKNOWN, "File", "")


def by_content(data: bytes, name: str = "") -> Optional[FileType]:
    """What the leading bytes say this is, or ``None`` when they say nothing.

    The name is consulted only to tell apart things that genuinely share a
    signature; every ZIP-based document looks exactly like a ZIP archive.
    """
    if not data:
        return None
    for signature, kind, label in _SIGNATURES:
        if data.startswith(signature):
            # "MZ" and "BM" are two bytes and turn up inside plain text often
            # enough to be worth a second opinion.
            if signature in (b"MZ", b"BM") and _looks_textual(data):
                break
            return FileType(kind, label, "content")
    if data.startswith(_ZIP_MAGIC):
        extension = extension_of(name)
        if extension in DOCUMENT_CONTAINERS:
            return FileType(Kind.DOCUMENT, DOCUMENT_CONTAINERS[extension],
                            "content")
        label = _ARCHIVES.get(extension, "ZIP archive")
        return FileType(Kind.ARCHIVE, label, "content")
    if _looks_textual(data):
        named = by_name(name)
        if named.kind is Kind.TEXT:
            return FileType(Kind.TEXT, named.label, "content")
        return FileType(Kind.TEXT, "Text", "content")
    return None


def identify(name: str = "", data: bytes = b"", path: str = "") -> FileType:
    """The best answer available, contents first and the name as backup."""
    if path and not data:
        try:
            with open(path, "rb") as handle:
                data = handle.read(8192)
        except OSError:
            data = b""
        name = name or path
    found = by_content(data, name)
    if found is not None:
        # A name that is more specific than the bytes wins on the label alone:
        # the bytes say "ZIP archive", the name says "Word document", and both
        # are true.
        named = by_name(name)
        if found.kind is named.kind and named.source == "name":
            return FileType(found.kind, named.label, "content")
        return found
    return by_name(name)


@functools.lru_cache(maxsize=8192)
def _sniffed(path: str, _size: int, _mtime: int) -> FileType:
    """Identify a file by reading its first bytes, remembering the answer.

    The size and modification time are arguments purely so that the cache
    invalidates itself when the file changes: a listing repaints far more often
    than its files are edited, and reading 512 bytes per row per repaint would
    be felt on a network share.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(512)
    except OSError:
        return FileType(Kind.UNKNOWN, "File", "")
    found = by_content(head, path)
    return found if found is not None else FileType(Kind.UNKNOWN, "File", "")


def identify_file(path: str, name: str = "") -> FileType:
    """What *path* is, using its name first and its contents only if needed.

    This is what the file list asks about the handful of entries that have no
    extension to go on: a ``README`` with no suffix, a compiled program, a
    core dump.  Everything with an extension is answered from the name alone
    and never touches the disk.
    """
    name = name or os.path.basename(path)
    named = by_name(name)
    if named.kind is not Kind.UNKNOWN or extension_of(name):
        return named
    try:
        stat = os.stat(path)
    except OSError:
        return named
    if not stat.st_size:
        return named
    return _sniffed(path, stat.st_size, int(stat.st_mtime))


def _looks_textual(data: bytes, sample: int = 8192) -> bool:
    """Is this plausibly text?  The same test ``file`` and ``git`` use.

    A NUL byte means binary, and so does a high proportion of bytes that are
    not printable in any encoding a text file would use.
    """
    head = data[:sample]
    if not head:
        return True
    if b"\x00" in head:
        # Every other byte a NUL is not binary, it is UTF-16 without a byte
        # order mark, which is what a great many text files written on
        # Windows look like, and they arrive inside downloaded archives all
        # the time.  Calling those binary showed the user a hex dump of an
        # ordinary README.
        return looks_utf16(head) is not None
    printable = sum(
        1 for byte in head
        if 32 <= byte < 127 or byte in (9, 10, 13, 12, 27) or byte >= 128
    )
    return printable / len(head) > 0.90


def looks_utf16(data: bytes, sample: int = 8192) -> Optional[str]:
    """``"utf-16-le"``, ``"utf-16-be"`` or ``None`` for BOM-less UTF-16.

    ASCII text encoded as UTF-16 is one NUL byte for every character, always
    on the same side of it.  That pattern is unmistakable, and it has to be
    looked for explicitly: ``bytes.decode("utf-8")`` accepts NUL happily, so a
    UTF-16 file decodes "successfully" into ``h\\x00e\\x00l\\x00l\\x00o`` and
    every search for a word in it comes back empty.
    """
    head = data[:sample]
    # Two bytes per character, and enough of them to be sure.
    if len(head) < 8 or len(head) % 2:
        head = head[: len(head) - len(head) % 2]
    if len(head) < 8:
        return None
    even = head[0::2]
    odd = head[1::2]
    for nulls, others, encoding in (
        (odd, even, "utf-16-le"),
        (even, odd, "utf-16-be"),
    ):
        if nulls.count(0) >= len(nulls) * 0.9 and others.count(0) <= len(others) * 0.1:
            return encoding
    return None


def decode(data: bytes) -> str:
    """Turn bytes into text the way a viewer should: never raising.

    Byte-order marks are honoured, BOM-less UTF-16 is recognised by its shape,
    UTF-8 is tried, and latin-1 is the floor: it maps every byte to
    something, so there is always an answer.
    """
    # The endian-agnostic codecs, not the -le/-be ones: those decode the mark
    # itself into a zero-width space at the front of the text, which then turns
    # up as a stray character in the viewer.  "utf-16" and "utf-32" read the
    # mark, pick the byte order from it, and drop it.  The four-byte marks are
    # tested first because a UTF-32-LE mark begins with a UTF-16-LE one.
    for bom, encoding in (
        (b"\xef\xbb\xbf", "utf-8-sig"),
        (b"\xff\xfe\x00\x00", "utf-32"),
        (b"\x00\x00\xfe\xff", "utf-32"),
        (b"\xff\xfe", "utf-16"),
        (b"\xfe\xff", "utf-16"),
    ):
        if data.startswith(bom):
            try:
                return data.decode(encoding, "replace")
            except (UnicodeDecodeError, LookupError):
                break
    # Before UTF-8, because UTF-8 accepts the NUL bytes and answers with
    # nonsense rather than failing over to something better.
    wide = looks_utf16(data)
    if wide:
        return data.decode(wide, "replace")
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode("latin-1", "replace")


# ----------------------------------------------------------------- documents
#
# OOXML, OpenDocument and EPUB are all ZIP containers holding XML.  Getting the
# text out needs no library: the markup is stripped with a regular expression
# rather than parsed, which is both faster and immune to the entity-expansion
# tricks an XML parser has to be defended against, and this is reading files
# that arrived inside somebody's archive.

_TAG = re.compile(r"<[^>]+>")
_BREAKS = (
    # Anything that ends a line in the source, turned into one in the output.
    re.compile(r"</w:p>|<w:br\b[^>]*/?>|</a:p>|</text:p>|</text:h>|"
               r"</table:table-row>|</p>|<br\s*/?>|</div>|</li>|</tr>", re.I),
    "\n",
)
_TABS = (re.compile(r"<w:tab\b[^>]*/?>|</table:table-cell>", re.I), "\t")
_PARAGRAPH_GAP = re.compile(r"\n{3,}")


def _strip_markup(xml: str) -> str:
    """Everything a person would read, and none of the angle brackets."""
    text = _BREAKS[0].sub(_BREAKS[1], xml)
    text = _TABS[0].sub(_TABS[1], text)
    text = _TAG.sub("", text)
    text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return _PARAGRAPH_GAP.sub("\n\n", text).strip()


def _members(archive: zipfile.ZipFile, wanted, limit: int) -> List[str]:
    """Read the named members, refusing to be talked into reading too much."""
    budget = limit
    parts: List[str] = []
    for name in wanted:
        try:
            info = archive.getinfo(name)
        except KeyError:
            continue
        if info.file_size > budget:
            break
        budget -= info.file_size
        try:
            parts.append(archive.read(name).decode("utf-8", "replace"))
        except (OSError, zipfile.BadZipFile, RuntimeError):
            continue
    return parts


def _sorted_slides(names: List[str], prefix: str, suffix: str) -> List[str]:
    """Slide 2 before slide 10, which sorting the names alphabetically is not."""
    def order(name: str) -> Tuple[int, str]:
        digits = re.findall(r"(\d+)", name)
        return (int(digits[-1]) if digits else 0, name)

    return sorted(
        (n for n in names if n.startswith(prefix) and n.endswith(suffix)),
        key=order,
    )


def document_text(data: bytes = b"", path: str = "") -> Optional[str]:
    """The readable text of an OOXML, OpenDocument or EPUB file.

    ``None`` when this is not a document LinRAR can read, or when reading it
    failed; the caller falls through to its next option rather than showing an
    error, because failing to preview something is not an error worth a dialog.
    """
    import io

    try:
        source = io.BytesIO(data) if data else path
        if not data and not path:
            return None
        with zipfile.ZipFile(source) as archive:
            names = archive.namelist()
            text = _read_document(archive, names)
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, KeyError):
        return None
    if not text:
        return None
    return text[:MAX_TEXT_CHARS]


def _read_document(archive: zipfile.ZipFile, names: List[str]) -> str:
    limit = MAX_DOCUMENT_BYTES

    # -- OOXML: Word, PowerPoint, Excel ---------------------------------
    if "word/document.xml" in names:
        parts = _members(archive, ["word/document.xml"], limit)
        return _strip_markup("".join(parts))

    slides = _sorted_slides(names, "ppt/slides/slide", ".xml")
    if slides:
        pages = []
        for index, name in enumerate(slides, 1):
            body = _strip_markup("".join(_members(archive, [name], limit)))
            pages.append(f"--- Slide {index} ---\n{body}" if body
                         else f"--- Slide {index} ---")
        return "\n\n".join(pages)

    sheets = _sorted_slides(names, "xl/worksheets/sheet", ".xml")
    if sheets or "xl/workbook.xml" in names:
        return _read_workbook(archive, names, sheets, limit)

    # -- OpenDocument: Writer, Calc, Impress, Draw ----------------------
    if "content.xml" in names:
        return _strip_markup("".join(_members(archive, ["content.xml"], limit)))

    # -- EPUB ------------------------------------------------------------
    chapters = [
        name for name in names
        if name.lower().endswith((".xhtml", ".html", ".htm"))
        and not name.startswith("__MACOSX")
    ]
    if chapters:
        pages = []
        for name in sorted(chapters):
            body = _strip_markup("".join(_members(archive, [name], limit)))
            if body:
                pages.append(body)
        return "\n\n".join(pages)
    return ""


_SHARED_STRING = re.compile(r"<si>(.*?)</si>", re.S)
_CELL = re.compile(r"<c\b([^>]*)>(.*?)</c>|<c\b([^>]*)/>", re.S)
_VALUE = re.compile(r"<v>(.*?)</v>", re.S)
_INLINE = re.compile(r"<is>(.*?)</is>", re.S)
_ROW = re.compile(r"<row\b[^>]*>(.*?)</row>", re.S)


def _read_workbook(archive, names, sheets, limit: int) -> str:
    """A spreadsheet as tab-separated rows, which is what a preview wants.

    Excel keeps most cell text in one shared table and refers to it by index,
    so that has to be read first or every string cell reads as a number.
    """
    shared: List[str] = []
    if "xl/sharedStrings.xml" in names:
        blob = "".join(_members(archive, ["xl/sharedStrings.xml"], limit))
        shared = [_strip_markup(match) for match in _SHARED_STRING.findall(blob)]

    pages = []
    for index, name in enumerate(sheets, 1):
        blob = "".join(_members(archive, [name], limit))
        rows = []
        for row in _ROW.findall(blob):
            cells = []
            for attributes, body, empty_attributes in _CELL.findall(row):
                attributes = attributes or empty_attributes
                value = _VALUE.search(body or "")
                inline = _INLINE.search(body or "")
                if inline:
                    cells.append(_strip_markup(inline.group(1)))
                elif value is None:
                    cells.append("")
                elif 't="s"' in attributes:
                    try:
                        cells.append(shared[int(value.group(1))])
                    except (ValueError, IndexError):
                        cells.append("")
                else:
                    cells.append(html.unescape(_TAG.sub("", value.group(1))))
            if any(cell.strip() for cell in cells):
                rows.append("\t".join(cells))
        heading = f"--- Sheet {index} ---" if len(sheets) > 1 else ""
        if rows:
            pages.append("\n".join([heading, *rows]) if heading else "\n".join(rows))
    return "\n\n".join(pages)


def is_document_container(name: str) -> bool:
    """Is *name* a document that merely happens to be stored as a ZIP?

    True for ``.docx`` and its relations.  These are opened as archives only
    when somebody asks for that explicitly; double-clicking one is a request
    for the application that owns it.
    """
    return extension_of(name) in DOCUMENT_CONTAINERS


def hex_dump(data: bytes, width: int = 16, limit: int = 64 * 1024) -> str:
    """A classic offset / hex / ASCII dump, for what nothing else can show."""
    lines = []
    body = data[:limit]
    for offset in range(0, len(body), width):
        chunk = body[offset:offset + width]
        hexed = " ".join(f"{byte:02x}" for byte in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{offset:08x}  {hexed:<{width * 3 - 1}}  |{text}|")
    if len(data) > limit:
        lines.append(f"... {len(data) - limit} more bytes")
    return "\n".join(lines)
