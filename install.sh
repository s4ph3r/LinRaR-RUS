#!/usr/bin/env bash
# LinRAR for Linux: installer.
#
# Sets up the Python environment, installs the command line tools LinRAR
# drives, puts a `linrar` launcher on the PATH, registers the application and
# its file types with the desktop, and adds right-click entries to the file
# managers that support them.
#
# It runs once.  A second run over a working install is refused rather than
# quietly repeating itself. Pass --reinstall if that is really what you want.
#
# Nothing outside this project folder is written without saying so first, and
# uninstall.sh reverses every one of those writes.

set -euo pipefail

APP_NAME="LinRAR"
APP_ID="linrar"
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"

MODE="user"          # user | system
WITH_DEPS=1          # install the rar/unrar/7z tools too
ASSUME_YES=0
KEEP_VENV=0
REINSTALL=0          # go ahead even though it is installed already
SHOW_STATUS=0        # report what is installed and stop
GLOBAL_CONFIG=0      # write /etc/linrar/linrar.conf from a user install too
PRINT_GLOBAL_CONFIG=0  # print that file's template and stop

#: Exit code used when the installer declines to do anything.
EXIT_REFUSED=3

# ---------------------------------------------------------------- helpers

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_BOLD=$'\033[1m'; C_DIM=$'\033[2m'; C_OK=$'\033[32m'
    C_WARN=$'\033[33m'; C_ERR=$'\033[31m'; C_OFF=$'\033[0m'
else
    C_BOLD=""; C_DIM=""; C_OK=""; C_WARN=""; C_ERR=""; C_OFF=""
fi

step()  { printf '%s==>%s %s\n' "$C_BOLD" "$C_OFF" "$*"; }
info()  { printf '    %s\n' "$*"; }
ok()    { printf '    %s✓%s %s\n' "$C_OK" "$C_OFF" "$*"; }
warn()  { printf '    %s!%s %s\n' "$C_WARN" "$C_OFF" "$*"; }
die()   { printf '%sошибка:%s %s\n' "$C_ERR" "$C_OFF" "$*" >&2; exit 1; }

usage() {
    cat <<EOF
${APP_NAME} — установщик

Использование: ./install.sh [опции]

  --user          установить только для текущего пользователя (по умолчанию)
  --system        установить для всех пользователей (нужны права администратора)
  --no-deps       пропустить установку rar/unrar/7z и сопутствующих
  --keep-venv     использовать существующий .venv вместо пересборки
  --global-config записать также /etc/linrar/linrar.conf (установка --system
                  всегда это делает; эта опция добавляет его к --user)
  --print-global-config
                  напечатать шаблон этого файла в stdout и завершить
  --reinstall     переустановить поверх существующей или восстановить
                  повреждённую  (--force делает то же)
  --status        сообщить, установлен ли ${APP_NAME}, и завершить
  -y, --yes       ничего не спрашивать, считать ответ «да»
  -h, --help      показать это сообщение

Повторный запуск поверх рабочей установки запрещён: сначала удалите,
либо передайте --reinstall.

Папка проекта никогда не перемещается: LinRAR запускается прямо отсюда,
а launcher просто ссылается на неё.
EOF
}

confirm() {
    [ "$ASSUME_YES" = "1" ] && return 0
    local reply
    printf '    %s [Y/n] ' "$1"
    read -r reply </dev/tty || reply="y"
    case "${reply:-y}" in [Yy]*|"") return 0 ;; *) return 1 ;; esac
}

have() { command -v "$1" >/dev/null 2>&1; }

# Run a command as root, however this system allows it.
ROOT_PREFIX=()
resolve_root() {
    if [ "$(id -u)" = "0" ]; then ROOT_PREFIX=(); return 0; fi
    if have sudo; then ROOT_PREFIX=(sudo); return 0; fi
    if have doas; then ROOT_PREFIX=(doas); return 0; fi
    if have pkexec; then ROOT_PREFIX=(pkexec); return 0; fi
    return 1
}

as_root() {
    if [ "$(id -u)" = "0" ]; then "$@"; return; fi
    [ ${#ROOT_PREFIX[@]} -gt 0 ] || return 1
    "${ROOT_PREFIX[@]}" "$@"
}

# ---------------------------------------------------------------- options

while [ $# -gt 0 ]; do
    case "$1" in
        --user)          MODE="user" ;;
        --system)        MODE="system" ;;
        --no-deps)       WITH_DEPS=0 ;;
        --keep-venv)     KEEP_VENV=1 ;;
        --global-config) GLOBAL_CONFIG=1 ;;
        --print-global-config) PRINT_GLOBAL_CONFIG=1 ;;
        --reinstall|--force) REINSTALL=1 ;;
        --status)        SHOW_STATUS=1 ;;
        -y|--yes)        ASSUME_YES=1 ;;
        -h|--help)       usage; exit 0 ;;
        *)               die "неизвестная опция: $1  ( попробуйте --help)" ;;
    esac
    shift
done

# LinRAR is a Linux application: the launcher, the desktop entry, the MIME
# associations, the file-manager menus and the tools it drives are all
# Linux-only.  --help still works anywhere, so this comes after the options.
KERNEL="$(uname -s 2>/dev/null || echo unknown)"
if [ "$KERNEL" != "Linux" ]; then
    printf '\n%s%s для Linux%s\n\n' "$C_BOLD" "$APP_NAME" "$C_OFF"
    die "этот установщик работает только на Linux (система сообщила '${KERNEL}').

    LinRAR использует Linux-версии rar, unrar, 7z и zip и регистрируется
    в окружении freedesktop.org, и того и другого здесь нет.
      * На Windows используйте WinRAR или 7-Zip.
      * На macOS — Keka или The Unarchiver.
      * Под WSL запускайте это внутри Linux-дистрибутива, а не на стороне
        Windows."
fi

if [ "$MODE" = "system" ]; then
    BIN_DIR="/usr/local/bin"
    DATA_DIR="/usr/local/share"
else
    BIN_DIR="${HOME}/.local/bin"
    DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
fi
APPS_DIR="${DATA_DIR}/applications"
ICON_DATA="${DATA_DIR}/icons"
ICON_DIR="${ICON_DATA}/hicolor/scalable/apps"
ICON_SIZES="16 22 24 32 48 64 128 256 512"
DESKTOP_FILE="${APPS_DIR}/${APP_ID}.desktop"
LAUNCHER="${BIN_DIR}/${APP_ID}"
MANIFEST="${APP_DIR}/.install-manifest"
RECEIPT="${APP_DIR}/.install-receipt"
RECEIPT_NAME="install-receipt"

# The system-wide settings file, read by every user's LinRAR before their own.
GLOBAL_CONFIG_DIR="/etc/${APP_ID}"
GLOBAL_CONFIG_FILE="${GLOBAL_CONFIG_DIR}/${APP_ID}.conf"

# Records every path we create so uninstall.sh can undo exactly this install.
# Truncated only once the installer has decided it is actually going to run.
record() { printf '%s\n' "$1" >> "${MANIFEST}.tmp"; }

write_file() {   # write_file <path> <mode>   (content on stdin)
    local path="$1" mode="${2:-644}" dir
    dir="$(dirname "$path")"
    if [ "$MODE" = "system" ]; then
        as_root mkdir -p "$dir"
        as_root tee "$path" >/dev/null
        as_root chmod "$mode" "$path"
    else
        mkdir -p "$dir"
        cat > "$path"
        chmod "$mode" "$path"
    fi
    record "$path"
}

install_file() { # install_file <source> <target> [mode]
    local source="$1" target="$2" mode="${3:-644}"
    write_file "$target" "$mode" < "$source"
}

# --------------------------------------------------- the global config file
#
# One file, read by every user's LinRAR before their own, so a machine can be
# set up once.  Printed by --print-global-config, and written to
# /etc/linrar/linrar.conf by --global-config (which --system implies).

global_config_template() {
    cat <<'CONFEOF'
; LinRAR: общесистемная конфигурация
;
; Всё, что задано здесь, действует для всех пользователей этой машины.
; Создано install.sh и больше никогда не перезаписывается, так что его
; можно безопасно редактировать.
;
; Комментарии начинаются с точки с запятой. Символ '#' здесь НЕ комментарий:
; парсер прочитает "#theme=light" как настройку с именем "#theme".
;
; Файлы читаются в этом порядке, каждый перекрывает предыдущий:
;
;     /etc/xdg/LinRAR/linrar.conf      (and any other $XDG_CONFIG_DIRS entry)
;     /etc/linrar/linrar.conf          this file
;     /etc/linrar/conf.d/*.conf        drop-ins, in name order
;     ~/.config/LinRAR/linrar.conf     each user's own choices
;
; Так что значение здесь — это *по умолчанию*: пользователь всё равно может
; изменить его в Параметры > Настройки, и его выбор победит. Чтобы запретить,
; укажите ключ в секции [policy] в конце: запертый ключ сохраняет значение,
; заданное здесь, становится серым везде в интерфейсе и не меняется при сохранении.
;
; Посмотреть, во что это всё в итоге разрешается, можно так:
;
;     linrar --config-info
;
; Все настройки ниже закомментированы, поэтому файл сам по себе ничего не
; меняет. Раскомментируйте нужные. Ключи должны находиться под заголовком
; секции: ключ, написанный выше первой секции, не читается.

[view]
; light (светлая) или dark (тёмная)
theme=winrar-classic-dark
; details, list, small, large или tiles
;mode=details
; compact, normal или relaxed
;row_height=normal
; дерево папок рядом со списком файлов и с какой стороны оно находится
show_tree=false
;tree_side=left
;show_hidden=false
;show_toolbar=true
;show_address=true
;show_status=true
;grid_lines=false
;alternate_rows=false

[toolbar]
; 16, 24, 32 или 48
icon_size=48
; under, beside, icon или text
;style=under
; кнопки по порядку; "|" — разделитель
;items=add, extract_to, test, view, delete, |, find, wizard, info

[compression]
; RAR, RAR4, ZIP или 7Z
;format=RAR
; 0 без сжатия, 1 самое быстрое, 2 быстрое, 3 обычное, 4 хорошее, 5 лучшее
;method=3
;solid=false
;recovery=false
;recovery_percent=3
;test_after=false
;store_paths=true

[extract]
; ask, overwrite, skip или rename
;overwrite=ask
;update=replace
;no_paths=false
;subfolders=false

[places]
; с чего начинается «Извлечь файлы...»
;extract_folder=/home

[paths]
; Указать конкретную программу вместо того, чтобы LinRAR искал её сам.
; Если ключ не указан, поиск идёт в PATH, /usr/local/bin, /opt/rar,
; ~/.local/bin, /snap/bin, а также в профили Flatpak и Nix.
;rar=/opt/rar/rar
;unrar=/usr/bin/unrar
;sevenzip=/usr/bin/7z
;zip=/usr/bin/zip

[admin]
; как запрашивать права администратора: auto, pkexec, sudo или doas
;method=auto

[policy]
; Ключи, которые пользователь не может менять. Ключ — это секция и имя,
; соединённые слэшем, и работают шаблонные символы, так что "paths/*"
; охватывает все четыре программы:
;
;locked=view/theme, paths/*, admin/method
;
; Или запереть все ключи, которые задаёт этот файл, не перечисляя их дважды:
;lock_all=false
;
; Геометрию окна и версию конфигурации запереть нельзя: это не настройки,
; и их фиксация сломала бы окно, а не управляла им.
CONFEOF
}

if [ "$PRINT_GLOBAL_CONFIG" = "1" ]; then
    # Nothing else runs: this is for
    #     sudo ./install.sh --print-global-config > /etc/linrar/linrar.conf
    global_config_template
    exit 0
fi

# ------------------------------------------------------ is it here already?
#
# A receipt is left behind by every install; uninstall.sh removes it.  It is
# written next to the project *and* into the data directory, so a system
# install is still recognised from a fresh clone of the repository.

receipt_locations() {
    printf '%s\n' \
        "$RECEIPT" \
        "${XDG_DATA_HOME:-$HOME/.local/share}/${APP_ID}/${RECEIPT_NAME}" \
        "/usr/local/share/${APP_ID}/${RECEIPT_NAME}" \
        "/usr/share/${APP_ID}/${RECEIPT_NAME}"
}

receipt_value() {  # receipt_value <file> <key>
    [ -f "$1" ] && sed -n "s/^$2=//p" "$1" | head -1
    return 0
}

INSTALL_STATE="none"     # none | installed | broken
FOUND_RECEIPT=""; FOUND_MODE=""; FOUND_VERSION=""; FOUND_DATE=""
FOUND_LAUNCHER=""; FOUND_PROJECT=""

detect_install() {
    local candidate
    # read, not word splitting: a home directory may contain a space.
    while IFS= read -r candidate; do
        [ -f "$candidate" ] || continue
        FOUND_RECEIPT="$candidate"
        FOUND_MODE="$(receipt_value "$candidate" mode)"
        FOUND_VERSION="$(receipt_value "$candidate" version)"
        FOUND_DATE="$(receipt_value "$candidate" date)"
        FOUND_LAUNCHER="$(receipt_value "$candidate" launcher)"
        FOUND_PROJECT="$(receipt_value "$candidate" project)"
        break
    done <<EOF
$(receipt_locations)
EOF
    if [ -n "$FOUND_RECEIPT" ]; then
        # A receipt whose launcher has since gone is a broken install, not an
        # installed one: reinstalling is the fix, and refusing would trap it.
        if [ -n "$FOUND_LAUNCHER" ] && [ -x "$FOUND_LAUNCHER" ]; then
            INSTALL_STATE="installed"
        else
            INSTALL_STATE="broken"
        fi
        return 0
    fi
    # No receipt: either a version from before receipts existed, or a partly
    # removed install.  The launcher itself is the evidence.
    for candidate in "${HOME}/.local/bin/${APP_ID}" \
                     "/usr/local/bin/${APP_ID}" "/usr/bin/${APP_ID}"; do
        if [ -e "$candidate" ]; then
            INSTALL_STATE="installed"
            FOUND_LAUNCHER="$candidate"
            FOUND_VERSION="not recorded (installed by an older version)"
            case "$candidate" in
                "$HOME"/*) FOUND_MODE="user" ;;
                *)         FOUND_MODE="system" ;;
            esac
            return 0
        fi
    done
    if [ -f "$MANIFEST" ]; then
        INSTALL_STATE="broken"
        FOUND_VERSION="not recorded"
    fi
    return 0
}

describe_install() {
    [ -n "$FOUND_VERSION" ]  && info "версия      ${FOUND_VERSION}"
    [ -n "$FOUND_DATE" ]     && info "установлен  ${FOUND_DATE}"
    [ -n "$FOUND_MODE" ]     && info "режим       ${FOUND_MODE}"
    [ -n "$FOUND_PROJECT" ]  && info "источник     ${FOUND_PROJECT}"
    [ -n "$FOUND_LAUNCHER" ] && info "launcher     ${FOUND_LAUNCHER}"
    [ -n "$FOUND_RECEIPT" ]  && info "запись       ${FOUND_RECEIPT}"
    return 0
}

printf '\n%s%s для Linux: установщик%s\n' "$C_BOLD" "$APP_NAME" "$C_OFF"
printf '%sproject: %s   mode: %s%s\n\n' "$C_DIM" "$APP_DIR" "$MODE" "$C_OFF"

for required in "linrar/__main__.py" "assets/linrar.svg" "requirements.txt"; do
    [ -f "${APP_DIR}/${required}" ] ||
        die "это не похоже на папку LinRAR (отсутствует ${required})"
done

detect_install

if [ "$SHOW_STATUS" = "1" ]; then
    case "$INSTALL_STATE" in
        installed)
            step "${APP_NAME} установлен"
            describe_install
            [ -f "$GLOBAL_CONFIG_FILE" ] &&
                info "общий cfg   ${GLOBAL_CONFIG_FILE}"
            printf '\n'
            exit 0 ;;
        broken)
            step "${APP_NAME} отмечен как установленный, но установка неполная"
            describe_install
            warn "отмеченный launcher отсутствует"
            info "восстановить:  ./install.sh --reinstall"
            printf '\n'
            exit 1 ;;
        *)
            step "${APP_NAME} не установлен"
            info "установить:  ./install.sh"
            printf '\n'
            exit 1 ;;
    esac
fi

if [ "$INSTALL_STATE" != "none" ] && [ "$REINSTALL" = "0" ]; then
    if [ "$INSTALL_STATE" = "installed" ]; then
        printf '%sошибка:%s %s уже установлен в этой системе.\n\n' \
            "$C_ERR" "$C_OFF" "$APP_NAME" >&2
    else
        printf '%sошибка:%s %s здесь отмечен как установленный, но\n' \
            "$C_ERR" "$C_OFF" "$APP_NAME" >&2
        printf '       установка неполная.\n\n' >&2
    fi
    describe_install
    printf '\n'
    info "Ничего не изменено.  Выберите один вариант:"
    info "  ./install.sh --reinstall   переустановить поверх, восстановив"
    info "  ./uninstall.sh             сначала удалить, затем чистая установка"
    info "  ./install.sh --status      показать это снова"
    printf '\n'
    exit "$EXIT_REFUSED"
fi

if [ "$INSTALL_STATE" != "none" ]; then
    step "Переустановка поверх существующей"
    describe_install
fi

# Past every reason to stop: from here on the installer writes things.
: > "${MANIFEST}.tmp"

if [ "$MODE" = "system" ] && ! resolve_root; then
    die "--system требует прав администратора, но sudo, doas и pkexec отсутствуют"
fi
resolve_root || true

# ---------------------------------------------------------------- 1. distro

step "Осмотр системы"
DISTRO_ID=""; DISTRO_NAME="this system"
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID="${ID:-}"
    DISTRO_NAME="${PRETTY_NAME:-${NAME:-this system}}"
    DISTRO_LIKE="${ID_LIKE:-}"
fi
info "дистрибутив: ${DISTRO_NAME}"

# Which machine this is.  LinRAR itself is Python and Qt and runs wherever its
# distribution builds them; what is architecture-dependent is `rar`, which
# RARLAB ships as a binary for four architectures, and the AppImage runtime.
# Naming the machine here means a POWER or RISC-V user is told once, plainly,
# rather than left wondering why one package will not install.
ARCH="$(uname -m 2>/dev/null || echo unknown)"
case "$ARCH" in
    x86_64|amd64)          ARCH_LABEL="64-bit x86";        RAR_BUILD=1 ;;
    i386|i486|i586|i686)   ARCH_LABEL="32-bit x86";        RAR_BUILD=1 ;;
    aarch64|arm64)         ARCH_LABEL="64-bit ARM";        RAR_BUILD=1 ;;
    armv7l|armv7*|armhf)   ARCH_LABEL="32-bit ARM";        RAR_BUILD=1 ;;
    riscv64)               ARCH_LABEL="64-bit RISC-V";     RAR_BUILD=0 ;;
    ppc64le)               ARCH_LABEL="64-bit POWER (LE)"; RAR_BUILD=0 ;;
    ppc64|ppc)             ARCH_LABEL="POWER";             RAR_BUILD=0 ;;
    s390x)                 ARCH_LABEL="IBM Z";             RAR_BUILD=0 ;;
    loongarch64|loong64)   ARCH_LABEL="64-bit LoongArch";  RAR_BUILD=0 ;;
    mips64el|mipsel|mips*) ARCH_LABEL="MIPS";              RAR_BUILD=0 ;;
    *)                     ARCH_LABEL="$ARCH";             RAR_BUILD=0 ;;
esac
info "архитектура: ${ARCH_LABEL} (${ARCH})"
if [ "$RAR_BUILD" = "0" ]; then
    warn "RARLAB не публикует 'rar' для ${ARCH_LABEL}"
    info "unrar, 7z и zip собираются здесь, так что LinRAR может читать и распаковывать"
    info "все форматы; только создание RAR-архивов требует 'rar'."
fi

PM=""
for candidate in "${DISTRO_ID}" ${DISTRO_LIKE:-}; do
    case "$candidate" in
        debian|ubuntu|pop|linuxmint|elementary|zorin|kali|raspbian|deepin|mx|\
        devuan|neon|tuxedo|parrot|pureos|trisquel|nitrux|siduction|sparky|\
        antix|q4os|bodhi|peppermint|linuxlite|feren|regolith|ubuntukylin|\
        kylin|openkylin|uos|astra|bunsenlabs|crunchbang|lmde|refracta|\
        rasbian|armbian|dietpi|libreelec|batocera|volumio|osmc|\
        endless|vanilla|blendos|pika|zinc|wubuntu)            PM="apt" ;;
        fedora|rhel|centos|rocky|almalinux|nobara|ol|scientific|amzn|\
        qubes|mageia|openeuler|anolis|circle|eurolinux|navylinux|\
        springdale|risios|ultramarine|asahi|azurelinux|mariner|\
        openanolis|tencentos|alinux|bclinux|kylinsec)         PM="dnf" ;;
        arch|manjaro|endeavouros|garuda|cachyos|artix|arcolinux|\
        archcraft|steamos|archbang|blackarch|parabola|hyperbola|\
        crystal|rebornos|obarun|archman|instantos|athena|\
        biglinux|xerolinux|snal|bluestar)                     PM="pacman" ;;
        opensuse*|suse|sles|sled|tumbleweed|leap|geckolinux|\
        aeon|kalpa|microos|slowroll)                          PM="zypper" ;;
        alpine|postmarketos|chimera|wolfi|adelie)             PM="apk" ;;
        void)                                                 PM="xbps" ;;
        solus)                                                PM="eopkg" ;;
        gentoo|funtoo|calculate|redcore|sabayon|pentoo|\
        exherbo)                                              PM="emerge" ;;
        nixos)                                                PM="nix" ;;
        guix|guixsd)                                          PM="guix" ;;
        slackware|salix|slax|porteus|absolute|zenwalk)        PM="slackpkg" ;;
        clear-linux-os)                                       PM="swupd" ;;
        openmandriva|pclinuxos|rosa)                          PM="dnf" ;;
        altlinux|alt)                                         PM="apt-rpm" ;;
        crux)                                                 PM="prt-get" ;;
        nutyx)                                                PM="cards" ;;
        slitaz)                                               PM="tazpkg" ;;
        pisi|pardus)                                          PM="apt" ;;
        openwrt|lede|entware)                                 PM="opkg" ;;
        sourcemage)                                           PM="sorcery" ;;
    esac
    [ -n "$PM" ] && break
done
if [ -z "$PM" ]; then
    # No os-release match: ask the machine what it actually has.  The order
    # matters -- apt-rpm systems (ALT Linux) also answer to `apt`, so the
    # rpm-flavoured check has to come first.
    if have apt-get && have rpm && ! have dpkg; then
        PM="apt-rpm"
    else
        for candidate in apt-get apt dnf5 dnf yum pacman zypper apk \
                         xbps-install eopkg emerge nix-env guix swupd \
                         slackpkg urpmi prt-get cards tazpkg opkg; do
            if have "$candidate"; then
                case "$candidate" in
                    apt-get|apt)  PM="apt" ;;
                    dnf5|dnf|yum) PM="dnf" ;;
                    xbps-install) PM="xbps" ;;
                    nix-env)      PM="nix" ;;
                    urpmi)        PM="urpmi" ;;
                    *)            PM="$candidate" ;;
                esac
                break
            fi
        done
    fi
fi

# Image-based distributions (Silverblue, Kinoite, Bazzite, Aurora, uBlue...)
# layer packages instead of installing them, and /usr is read only.
IMMUTABLE=0
if have rpm-ostree && [ -f /run/ostree-booted ]; then
    IMMUTABLE=1
    PM="rpm-ostree"
fi

[ -n "$PM" ] && info "менеджер пакетов: ${PM}" || warn "известный менеджер пакетов не найден"
[ "$IMMUTABLE" = "1" ] && info "image-based система: пакеты добавляются слоем, применяются после перезагрузки"

# ---------------------------------------------------------------- 2. tools

pm_install() {  # pm_install <package>...
    [ $# -gt 0 ] || return 0
    case "$PM" in
        apt)
            have apt-get && as_root apt-get install -y "$@" \
                         || as_root apt install -y "$@" ;;
        dnf)
            if have dnf5;  then as_root dnf5 install -y "$@"
            elif have dnf; then as_root dnf install -y "$@"
            else                as_root yum install -y "$@"; fi ;;
        pacman)     as_root pacman -S --noconfirm --needed "$@" ;;
        zypper)     as_root zypper install -y "$@" ;;
        apk)        as_root apk add "$@" ;;
        xbps)       as_root xbps-install -y "$@" ;;
        eopkg)      as_root eopkg install -y "$@" ;;
        emerge)     as_root emerge --noreplace "$@" ;;
        swupd)      as_root swupd bundle-add "$@" ;;
        slackpkg)   as_root slackpkg install "$@" ;;
        rpm-ostree) as_root rpm-ostree install --idempotent --apply-live "$@" \
                    || as_root rpm-ostree install --idempotent "$@" ;;
        nix)        nix-env -iA "$@" ;;
        # ALT Linux: apt speaking to an RPM database.  Same command line as
        # Debian's apt, entirely different package names.
        apt-rpm)    as_root apt-get install -y "$@" ;;
        urpmi)      as_root urpmi --auto "$@" ;;
        guix)       guix install "$@" ;;
        opkg)       as_root opkg update >/dev/null 2>&1 || true
                    as_root opkg install "$@" ;;
        prt-get)    as_root prt-get depinst "$@" ;;
        cards)      as_root cards install "$@" ;;
        tazpkg)     as_root tazpkg get-install "$@" ;;
        sorcery)    as_root cast "$@" ;;
        *)          return 1 ;;
    esac
}

packages_for() {  # packages_for <role>
    case "$PM:$1" in
        apt:python)    echo "python3 python3-venv python3-pip" ;;
        apt:qt)        echo "libxcb-cursor0 libxcb-xinerama0 libgl1" ;;
        apt:archive)   echo "unrar p7zip-full zip squashfs-tools" ;;
        apt:rar)       echo "rar" ;;
        apt:keyring)   echo "libsecret-tools" ;;

        dnf:python)    echo "python3 python3-pip" ;;
        dnf:qt)        echo "xcb-util-cursor mesa-libGL" ;;
        dnf:archive)   echo "unrar p7zip p7zip-plugins zip squashfs-tools" ;;
        dnf:rar)       echo "rar" ;;
        dnf:keyring)   echo "libsecret" ;;

        pacman:python) echo "python python-pip" ;;
        pacman:qt)     echo "xcb-util-cursor" ;;
        pacman:archive) echo "unrar p7zip zip squashfs-tools" ;;
        pacman:rar)    echo "" ;;   # AUR only
        pacman:keyring) echo "libsecret" ;;

        zypper:python) echo "python3 python3-pip" ;;
        zypper:qt)     echo "libxcb-cursor0" ;;
        zypper:archive) echo "unrar p7zip-full zip squashfs" ;;
        zypper:rar)    echo "rar" ;;
        zypper:keyring) echo "libsecret-tools" ;;

        apk:python)    echo "python3 py3-pip" ;;
        apk:qt)        echo "libxcb" ;;
        apk:archive)   echo "unrar p7zip zip squashfs-tools" ;;
        apk:rar)       echo "rar" ;;
        apk:keyring)   echo "libsecret" ;;

        xbps:python)   echo "python3 python3-pip" ;;
        xbps:qt)       echo "xcb-util-cursor" ;;
        xbps:archive)  echo "unrar p7zip zip squashfs-tools" ;;
        xbps:rar)      echo "" ;;
        xbps:keyring)  echo "libsecret" ;;

        eopkg:python)  echo "python3" ;;
        eopkg:qt)      echo "xcb-util-cursor" ;;
        eopkg:archive) echo "unrar p7zip zip squashfs-tools" ;;
        eopkg:rar)     echo "rar" ;;
        eopkg:keyring) echo "libsecret" ;;

        emerge:python)  echo "dev-lang/python" ;;
        emerge:qt)      echo "x11-libs/xcb-util-cursor" ;;
        emerge:archive) echo "app-arch/unrar app-arch/p7zip app-arch/zip sys-fs/squashfs-tools" ;;
        emerge:rar)     echo "app-arch/rar" ;;
        emerge:keyring) echo "app-crypt/libsecret" ;;

        rpm-ostree:python)  echo "python3 python3-pip" ;;
        rpm-ostree:qt)      echo "xcb-util-cursor mesa-libGL" ;;
        rpm-ostree:archive) echo "unrar p7zip p7zip-plugins zip squashfs-tools" ;;
        rpm-ostree:rar)     echo "" ;;
        rpm-ostree:keyring) echo "libsecret" ;;

        swupd:python)  echo "python-basic" ;;
        swupd:qt)      echo "desktop-libs" ;;
        swupd:archive) echo "archive-tools" ;;
        swupd:rar)     echo "" ;;
        swupd:keyring) echo "" ;;

        # ALT Linux: apt over rpm, with its own naming ("libX" not "libX0").
        apt-rpm:python)  echo "python3 python3-module-pip" ;;
        apt-rpm:qt)      echo "libxcb-cursor libGL" ;;
        apt-rpm:archive) echo "unrar p7zip zip squashfs-tools" ;;
        apt-rpm:rar)     echo "rar" ;;
        apt-rpm:keyring) echo "libsecret" ;;

        # Mageia and ROSA, when urpmi is the front end rather than dnf.
        urpmi:python)  echo "python3 python3-pip" ;;
        urpmi:qt)      echo "lib64xcb-cursor0 lib64mesagl1" ;;
        urpmi:archive) echo "unrar p7zip zip squashfs-tools" ;;
        urpmi:rar)     echo "rar" ;;
        urpmi:keyring) echo "libsecret" ;;

        guix:python)   echo "python" ;;
        guix:qt)       echo "xcb-util-cursor mesa" ;;
        guix:archive)  echo "unrar-free p7zip zip squashfs-tools" ;;
        guix:rar)      echo "" ;;      # nonfree; not in the Guix channels
        guix:keyring)  echo "libsecret" ;;

        opkg:python)   echo "python3 python3-pip python3-venv" ;;
        opkg:qt)       echo "" ;;
        opkg:archive)  echo "unrar p7zip zip" ;;
        opkg:rar)      echo "" ;;
        opkg:keyring)  echo "" ;;

        prt-get:python)  echo "python3" ;;
        prt-get:qt)      echo "xcb-util-cursor" ;;
        prt-get:archive) echo "unrar p7zip zip squashfs-tools" ;;
        prt-get:rar)     echo "" ;;
        prt-get:keyring) echo "libsecret" ;;

        cards:python)  echo "python3" ;;
        cards:qt)      echo "xcb-util-cursor" ;;
        cards:archive) echo "unrar p7zip zip squashfs-tools" ;;
        cards:rar)     echo "" ;;
        cards:keyring) echo "libsecret" ;;

        tazpkg:python)  echo "python3" ;;
        tazpkg:qt)      echo "" ;;
        tazpkg:archive) echo "unrar p7zip zip" ;;
        tazpkg:rar)     echo "" ;;
        tazpkg:keyring) echo "" ;;

        slackpkg:python)  echo "python3" ;;
        slackpkg:qt)      echo "" ;;
        slackpkg:archive) echo "p7zip zip squashfs-tools" ;;
        slackpkg:rar)     echo "" ;;
        slackpkg:keyring) echo "libsecret" ;;

        sorcery:python)  echo "python3" ;;
        sorcery:qt)      echo "xcb-util-cursor" ;;
        sorcery:archive) echo "unrar p7zip zip squashfs-tools" ;;
        sorcery:rar)     echo "" ;;
        sorcery:keyring) echo "libsecret" ;;

        *) echo "" ;;
    esac
}

if [ "$PM" = "nix" ]; then
    step "Обнаружен NixOS"
    info "NixOS устанавливает пакеты декларативно, поэтому этот скрипт не пытается."
    info "Добавьте это в конфигурацию (или nix-shell) и запустите снова с --no-deps:"
    info "  python3 unrar rar p7zip zip squashfs-tools libsecret"
    info "PyQt6 из pip требует nix-ld или окружение python с ним включённым."
    WITH_DEPS=0
fi

if [ "$MODE" = "system" ] && [ "$IMMUTABLE" = "1" ]; then
    warn "/usr только для чтения в image-based системе, устанавливаю для этого пользователя"
    MODE="user"
    BIN_DIR="${HOME}/.local/bin"
    DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
    APPS_DIR="${DATA_DIR}/applications"
    ICON_DATA="${DATA_DIR}/icons"
    ICON_DIR="${ICON_DATA}/hicolor/scalable/apps"
    DESKTOP_FILE="${APPS_DIR}/${APP_ID}.desktop"
    LAUNCHER="${BIN_DIR}/${APP_ID}"
fi

if [ "$WITH_DEPS" = "1" ] && [ -n "$PM" ]; then
    step "Установка инструментов, которые использует LinRAR"
    WANTED="$(packages_for python) $(packages_for qt) $(packages_for archive) $(packages_for keyring)"
    # shellcheck disable=SC2086
    set -- $WANTED
    info "пакеты: $*"
    if resolve_root; then
        if confirm "Install these with ${PM}?"; then
            if pm_install "$@"; then
                ok "пакеты установлены"
            else
                warn "некоторые пакеты не удалось установить, LinRAR всё равно будет работать,"
                warn "а Сервис > Зависимости может повторить попытку позже"
            fi
            RAR_PKG="$(packages_for rar)"
            if [ -n "$RAR_PKG" ]; then
                info "rar (shareware, создаёт RAR-архивы): ${RAR_PKG}"
                if confirm "Install ${RAR_PKG} too?"; then
                    # shellcheck disable=SC2086
                    if pm_install $RAR_PKG; then
                        ok "rar установлен"
                    else
                        warn "rar нет в ваших включённых репозиториях"
                        warn "(Ubuntu: включите 'multiverse'; Fedora: RPM Fusion nonfree)"
                    fi
                fi
            else
                warn "rar не упакован для ${PM}; *создание* RAR будет недоступно"
                warn "пока вы не установите бинарник RARLAB сами (чтение работает через unrar)"
            fi
        else
            info "пропущено"
        fi
    else
        warn "нет sudo/doas/pkexec, поэтому пакеты нельзя установить автоматически"
        warn "установите вручную: $*"
    fi
else
    [ "$WITH_DEPS" = "1" ] && warn "менеджер пакетов не обнаружен, пропускаю системные инструменты"
fi

# ---------------------------------------------------------------- 3. venv

step "Настройка окружения Python"
have python3 || die "python3 не установлен"
PY_OK="$(python3 -c 'import sys; print(1 if sys.version_info >= (3, 9) else 0)')"
[ "$PY_OK" = "1" ] || die "Требуется Python 3.9 или новее"
info "python: $(python3 --version 2>&1)"

VENV="${APP_DIR}/.venv"
if [ -d "$VENV" ] && [ "$KEEP_VENV" = "0" ]; then
    info "пересобираю существующее виртуальное окружение"
    rm -rf "$VENV"
fi
if [ ! -d "$VENV" ]; then
    if ! python3 -m venv "$VENV" 2>/dev/null; then
        warn "python3 -m venv не сработал; модуль venv здесь — отдельный пакет"
        case "$PM" in
            apt)    pm_install python3-venv python3-pip || true ;;
            dnf)    pm_install python3-libs python3-pip || true ;;
            zypper) pm_install python3-venv python3-pip || true ;;
            *)      : ;;
        esac
        python3 -m venv "$VENV" 2>/dev/null ||
            python3 -m venv --without-pip "$VENV" ||
            die "не удалось создать виртуальное окружение; установите пакет python3-venv вашего дистрибутива"
    fi
fi
if ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
    info "настраиваю pip внутри окружения"
    "$VENV/bin/python" -m ensurepip --upgrade >/dev/null 2>&1 ||
        die "в окружении нет pip; установите python3-pip и запустите снова"
fi
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null 2>&1 || true
info "устанавливаю PyQt6 (это может занять минуту)"
if ! "$VENV/bin/python" -m pip install -r "${APP_DIR}/requirements.txt"; then
    warn "установка wheel не удалась; пробую системный PyQt6"
    case "$PM" in
        apt)    pm_install python3-pyqt6 python3-pyqt6.qtsvg || true ;;
        dnf)    pm_install python3-pyqt6 python3-pyqt6-base || true ;;
        pacman) pm_install python-pyqt6 || true ;;
        zypper) pm_install python3-qt6 || true ;;
        apk)    pm_install py3-qt6 || true ;;
        xbps)   pm_install python3-PyQt6 || true ;;
        emerge) pm_install dev-python/PyQt6 || true ;;
        *)      : ;;
    esac
    # A venv that can see the system packages is the fallback of last resort.
    rm -rf "$VENV"
    python3 -m venv --system-site-packages "$VENV" ||
        die "не удалось установить PyQt6; установите его менеджером пакетов и запустите снова"
    "$VENV/bin/python" -c "import PyQt6.QtWidgets" 2>/dev/null ||
        die "PyQt6 всё ещё не импортируется; сначала установите python3-pyqt6 (или аналог)"
    info "использую системный PyQt6 через окружение --system-site-packages"
fi
ok "виртуальное окружение готово в .venv"

# The launcher and every desktop file below run this.
RUNNER="${VENV}/bin/python"

# ---------------------------------------------------------------- 4. launcher

step "Установка launcher"
mkdir -p "$BIN_DIR" 2>/dev/null || as_root mkdir -p "$BIN_DIR"
write_file "$LAUNCHER" 755 <<EOF
#!/usr/bin/env bash
# LinRAR launcher, generated by install.sh, removed by uninstall.sh.
#
# PYTHONPATH rather than cd: the working directory has to stay wherever the
# caller was, so relative file arguments still resolve.
export PYTHONPATH="${APP_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"

# Wayland sessions without the Qt wayland plugin (or with a broken one) leave
# Qt with nothing to talk to; fall back to X11 rather than refusing to start.
if [ -z "\${QT_QPA_PLATFORM:-}" ] && [ "\${XDG_SESSION_TYPE:-}" = "wayland" ]; then
    plugins="\$("${RUNNER}" -c 'import PyQt6.QtCore as c, os; print(os.path.join(c.QLibraryInfo.path(c.QLibraryInfo.LibraryPath.PluginsPath), "platforms"))' 2>/dev/null || true)"
    if [ -n "\$plugins" ] && [ ! -e "\$plugins/libqwayland-generic.so" ] \\
       && [ -n "\${DISPLAY:-}" ]; then
        export QT_QPA_PLATFORM=xcb
    fi
fi

# RESOURCE_NAME is Qt's own way to set the X11 WM_CLASS instance name, which is
# what the shell matches windows to this .desktop file (and so to the icon)
# with.  It must NOT be done by giving python a fake argv[0]: CPython works out
# where its standard library and virtual environment live from argv[0], so an
# argv[0] of "linrar" sends it looking for pyvenv.cfg next to this script,
# finds none, and falls back to the system interpreter without PyQt6.
export RESOURCE_NAME="${APP_ID}"
exec "${RUNNER}" -m linrar "\$@"
EOF
ok "${LAUNCHER}"

case ":${PATH}:" in
    *":${BIN_DIR}:"*) : ;;
    *) warn "${BIN_DIR} не в вашем PATH; добавьте это в профиль шелла:"
       warn "  export PATH=\"${BIN_DIR}:\$PATH\"" ;;
esac

# ---------------------------------------------------------------- 5. desktop

step "Регистрация в рабочем столе"

# The scalable icon, plus real raster sizes: some launchers never rasterise
# SVG, and the ones that do reach for the PNG first.
install_file "${APP_DIR}/assets/linrar.svg" "${ICON_DIR}/${APP_ID}.svg" 644
PNG_TMP="$(mktemp -d)"
if "$RUNNER" - "$PNG_TMP" "$APP_DIR" <<'PYEOF' >/dev/null 2>&1
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
target, project = sys.argv[1], sys.argv[2]
sys.path.insert(0, project)
from PyQt6.QtGui import QGuiApplication
app = QGuiApplication([])
from linrar.ui import icons
for size in (16, 22, 24, 32, 48, 64, 128, 256, 512):
    if not icons.export_png("app", size, os.path.join(target, f"{size}.png")):
        raise SystemExit(1)
PYEOF
then
    for size in $ICON_SIZES; do
        install_file "${PNG_TMP}/${size}.png" \
            "${ICON_DATA}/hicolor/${size}x${size}/apps/${APP_ID}.png" 644
    done
    # Legacy location, for the handful of launchers that still only look here.
    install_file "${PNG_TMP}/128.png" "${DATA_DIR}/pixmaps/${APP_ID}.png" 644
    ok "иконка (SVG + 9 растровых размеров)"
else
    warn "не удалось отрисовать PNG-иконки; придётся обойтись SVG"
fi
rm -rf "$PNG_TMP"

# gtk-update-icon-cache refuses to run on a theme directory with no index,
# and a user-level hicolor tree often has none.
if [ ! -f "${ICON_DATA}/hicolor/index.theme" ]; then
    {
        printf '[Icon Theme]\nName=Hicolor\nComment=Fallback icon theme\n'
        printf 'Directories=scalable/apps'
        for size in $ICON_SIZES; do printf ',%sx%s/apps' "$size" "$size"; done
        printf '\n\n[scalable/apps]\nSize=48\nType=Scalable\n'
        printf 'MinSize=8\nMaxSize=512\nContext=Applications\n'
        for size in $ICON_SIZES; do
            printf '\n[%sx%s/apps]\nSize=%s\nType=Fixed\nContext=Applications\n' \
                "$size" "$size" "$size"
        done
    } | write_file "${ICON_DATA}/hicolor/index.theme" 644
fi

# Types LinRAR becomes the *default* application for.  Archive formats and
# nothing else: these are files whose whole purpose is to be unpacked.
MIMES="application/x-rar;application/vnd.rar;application/x-rar-compressed;\
application/zip;application/x-zip-compressed;application/x-7z-compressed;\
application/x-tar;application/gzip;application/x-gzip;application/x-bzip2;\
application/x-xz;application/x-compressed-tar;application/x-bzip-compressed-tar;\
application/x-xz-compressed-tar;application/x-cd-image;application/x-cab;\
application/x-lzma;application/zstd;application/x-zstd-compressed-tar;\
application/x-lz4;application/x-lzip;application/x-lzop;application/x-arj;\
application/x-lha;application/x-lzh-compressed;application/x-ace;\
application/x-cpio;application/x-ms-wim;application/x-squashfs;\
application/x-xar;application/x-archive;application/x-compress;\
application/x-lrzip;application/x-lzma-compressed-tar;\
application/x-lz4-compressed-tar;application/x-tarz;application/x-cbr;\
application/x-cbz;application/vnd.comicbook-rar;application/vnd.comicbook+zip;"

# Types LinRAR can open but must never take over.  A .jar belongs to the JVM,
# a .deb to the package manager, an .epub to the reader, a .docx to the office
# suite -- LinRAR can look inside all of them, and says so by listing them in
# its desktop entry and its right-click menus, but it does not claim to be
# what should happen when one is double-clicked.  These are deliberately kept
# out of the xdg-mime default loop below.
MIMES_SECONDARY="application/java-archive;\
application/vnd.android.package-archive;application/epub+zip;\
application/vnd.debian.binary-package;application/x-deb;application/x-rpm;\
application/x-redhat-package-manager;application/x-apple-diskimage;\
application/x-msi;application/x-iso9660-appimage;application/vnd.snap;\
application/x-source-rpm;application/x-xpinstall;\
application/vnd.openxmlformats-officedocument.wordprocessingml.document;\
application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;\
application/vnd.openxmlformats-officedocument.presentationml.presentation;\
application/vnd.oasis.opendocument.text;\
application/vnd.oasis.opendocument.spreadsheet;\
application/vnd.oasis.opendocument.presentation;"

#: What the desktop entry and the context menus offer: everything LinRAR can
#: open, whether or not it should be the default for it.
MIMES_ALL="${MIMES}${MIMES_SECONDARY}"

write_file "$DESKTOP_FILE" 644 <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=LinRAR
GenericName=Менеджер архивов
Comment=Create and extract RAR, ZIP and 7z archives
Exec=${LAUNCHER} %F
TryExec=${LAUNCHER}
Icon=${APP_ID}
Terminal=false
StartupNotify=true
StartupWMClass=LinRAR
Categories=Utility;Archiving;Compression;FileTools;
MimeType=${MIMES_ALL}
Keywords=archive;rar;zip;7z;compress;extract;unpack;
Actions=ExtractHere;ExtractTo;ExtractFolder;Compress;

[Desktop Action ExtractHere]
Name=Извлечь в текущую папку
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-here %F

[Desktop Action ExtractTo]
Name=Извлечь файлы...
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-to %F

[Desktop Action ExtractFolder]
Name=Извлечь в новую папку
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-folder %F

[Desktop Action Compress]
Name=Добавить в архив...
Icon=${APP_ID}
Exec=${LAUNCHER} --add %F
EOF
ok "${DESKTOP_FILE}"

# ---------------------------------------------------------------- 6. menus

step "Добавление пунктов контекстного меню в файловые менеджеры"

# Every file manager wants the same list in a slightly different punctuation,
# so it is written once here and reshaped where it is used.  Keeping them in
# step is the whole point: an archive LinRAR can open should offer the same
# menu whichever desktop the user happens to be on.
ARCHIVE_SUFFIXES="rar cbr r00 zip zipx cbz jar apk epub xpi whl 7z cb7 \
tar gz tgz bz2 tbz tbz2 xz txz zst tzst lzma tlz lz lz4 z cab iso img \
arj lzh lha ace deb udeb rpm ar cpio wim swm esd dmg msi squashfs sfs \
snap vhd vhdx xar pkg sfx appimage"

# "rar;zip;7z;" -- Nemo's Extensions key and Deepin's X-DFM-SupportSuffix.
suffix_list() {
    local out="" suffix
    for suffix in $ARCHIVE_SUFFIXES; do out="${out}${suffix};"; done
    printf '%s' "$out"
}
# "*.rar;*.zip;" -- Thunar's patterns and the DES-EMA action files.
pattern_list() {
    local out="" suffix
    for suffix in $ARCHIVE_SUFFIXES; do out="${out}*.${suffix};"; done
    printf '%s' "${out%;}"
}
SUFFIXES="$(suffix_list)"
PATTERNS="$(pattern_list)"

# -- KDE / Dolphin: a service menu with four actions --
for kde_dir in "${DATA_DIR}/kio/servicemenus" "${DATA_DIR}/kservices5/ServiceMenus"; do
    write_file "${kde_dir}/${APP_ID}.desktop" 755 <<EOF
[Desktop Entry]
Type=Service
ServiceTypes=KonqPopupMenu/Plugin
MimeType=${MIMES_ALL}inode/directory;
Actions=LinRARExtractHere;LinRARExtractTo;LinRARExtractFolder;LinRARCompress;LinRAROpen;
X-KDE-Priority=TopLevel
Icon=${APP_ID}
X-KDE-Submenu=LinRAR

[Desktop Action LinRAROpen]
Name=Открыть в LinRAR
Icon=${APP_ID}
Exec=${LAUNCHER} %F

[Desktop Action LinRARExtractHere]
Name=Извлечь в текущую папку
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-here %F

[Desktop Action LinRARExtractTo]
Name=Извлечь файлы...
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-to %F

[Desktop Action LinRARExtractFolder]
Name=Извлечь в новую папку
Icon=${APP_ID}
Exec=${LAUNCHER} --extract-folder %F

[Desktop Action LinRARCompress]
Name=Добавить в архив...
Icon=${APP_ID}
Exec=${LAUNCHER} --add %F
EOF
done
ok "сервисное меню Dolphin (KDE)"

# -- Nemo (Cinnamon): real top-level context menu actions --
nemo_action() {  # nemo_action <file> <label> <flag> <selection> <extensions>
    write_file "${DATA_DIR}/nemo/actions/$1" 644 <<EOF
[Nemo Action]
Name=$2
Comment=$2 (LinRAR)
Exec=${LAUNCHER} $3 %F
Icon-Name=${APP_ID}
Selection=$4
Extensions=$5
Quote=double
EOF
}
if [ "$MODE" = "user" ] || [ -d /usr/share/nemo ]; then
    nemo_action "linrar-extract-here.nemo_action" "Извлечь в текущую папку" \
        "--extract-here" "notnone" "$SUFFIXES"
    nemo_action "linrar-extract-to.nemo_action" "Извлечь файлы..." \
        "--extract-to" "notnone" "$SUFFIXES"
    # Nemo expands %e in the label to the first selected file's name with the
    # extension stripped, wrapped in quotes with a trailing slash, so for
    # sample.zip the item reads «Извлечь в "sample/"».  The other managers
    # get no such token and keep the static label below.
    nemo_action "linrar-extract-folder.nemo_action" "Извлечь в \"%e/\"" \
        "--extract-folder" "notnone" "$SUFFIXES"
    nemo_action "linrar-compress.nemo_action" "Добавить в архив..." \
        "--add" "notnone" "any"
    ok "действия Nemo"
fi

# -- Nautilus / Nemo / Caja scripts: the portable fallback --
for scripts_dir in \
    "${DATA_DIR}/nautilus/scripts" \
    "${DATA_DIR}/nemo/scripts" \
    "${DATA_DIR}/caja/scripts"
do
    write_file "${scripts_dir}/LinRAR - Извлечь в текущую папку" 755 <<EOF
#!/usr/bin/env bash
# Generated by LinRAR's installer.
IFS=\$'\n'
exec "${LAUNCHER}" --extract-here \$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS \\
                                 \$NEMO_SCRIPT_SELECTED_FILE_PATHS \\
                                 \$CAJA_SCRIPT_SELECTED_FILE_PATHS
EOF
    write_file "${scripts_dir}/LinRAR - Извлечь файлы..." 755 <<EOF
#!/usr/bin/env bash
IFS=\$'\n'
exec "${LAUNCHER}" --extract-to \$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS \\
                                \$NEMO_SCRIPT_SELECTED_FILE_PATHS \\
                                 \$CAJA_SCRIPT_SELECTED_FILE_PATHS
EOF
    write_file "${scripts_dir}/LinRAR - Извлечь в новую папку" 755 <<EOF
#!/usr/bin/env bash
IFS=\$'\n'
exec "${LAUNCHER}" --extract-folder \$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS \\
                                     \$NEMO_SCRIPT_SELECTED_FILE_PATHS \\
                                     \$CAJA_SCRIPT_SELECTED_FILE_PATHS
EOF
    write_file "${scripts_dir}/LinRAR - Добавить в архив..." 755 <<EOF
#!/usr/bin/env bash
IFS=\$'\n'
exec "${LAUNCHER}" --add \$NAUTILUS_SCRIPT_SELECTED_FILE_PATHS \\
                         \$NEMO_SCRIPT_SELECTED_FILE_PATHS \\
                         \$CAJA_SCRIPT_SELECTED_FILE_PATHS
EOF
done
ok "скрипты Nautilus / Nemo / Caja"

# -- Thunar (XFCE): merge into its custom-actions file --
THUNAR_UCA="${XDG_CONFIG_HOME:-$HOME/.config}/Thunar/uca.xml"
if [ "$MODE" = "user" ] && have python3; then
    if python3 - "$THUNAR_UCA" "$LAUNCHER" "$PATTERNS" <<'PYEOF'
import os, shutil, sys, xml.etree.ElementTree as ET

path, launcher = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(path), exist_ok=True)
if os.path.exists(path):
    shutil.copy2(path, path + ".linrar-backup")
    try:
        tree = ET.parse(path)
        root = tree.getroot()
    except ET.ParseError:
        sys.exit(1)
else:
    root = ET.Element("actions")
    tree = ET.ElementTree(root)

patterns = sys.argv[3] if len(sys.argv) > 3 else "*.rar;*.zip;*.7z"
ACTIONS = [
    ("LinRAR: Извлечь в текущую папку", "--extract-here", "<archives>", patterns),
    ("LinRAR: Извлечь файлы...", "--extract-to", "<archives>", patterns),
    ("LinRAR: Извлечь в новую папку", "--extract-folder", "<archives>",
     patterns),
    ("LinRAR: Добавить в архив...", "--add", "<любой файл>", "*"),
]
existing = {action.findtext("name", "") for action in root.findall("action")}
added = 0
for name, flag, description, patterns in ACTIONS:
    if name in existing:
        continue
    action = ET.SubElement(root, "action")
    for tag, text in (
        ("icon", "linrar"),
        ("name", name),
        ("unique-id", f"linrar-{flag.strip('-')}"),
        ("command", f'"{launcher}" {flag} %F'),
        ("description", description),
        ("patterns", patterns),
    ):
        ET.SubElement(action, tag).text = text
    for tag in ("directories", "audio-files", "image-files", "other-files",
                "text-files", "video-files"):
        ET.SubElement(action, tag)
    added += 1
if added:
    tree.write(path, encoding="UTF-8", xml_declaration=True)
PYEOF
    then
        record "$THUNAR_UCA"
        ok "действия Thunar (предыдущий файл сохранён рядом как резервная копия)"
    else
        warn "не удалось обновить uca.xml Thunar; не тронуто"
    fi
fi

# -- PCManFM, PCManFM-Qt, SpaceFM: the freedesktop action spec --
#
# DES-EMA ("Desktop Entry Specification - Extension: Menu Actions") is the one
# right-click format more than one project agreed on.  LXDE, LXQt, SpaceFM and
# FileManager-Actions all read it out of $XDG_DATA_DIRS/file-manager/actions,
# so one set of files reaches all four.
action_file() {  # action_file <id> <label> <flag> <mimetypes>
    write_file "${DATA_DIR}/file-manager/actions/linrar-$1.desktop" 644 <<EOF
[Desktop Entry]
Type=Action
Name=$2
Tooltip=$2 (через ${APP_NAME})
Icon=${APP_ID}
Profiles=linrar;

[X-Action-Profile linrar]
Name=Default profile
Exec=${LAUNCHER} $3 %F
MimeTypes=$4
SelectionCount=>0
EOF
}
action_file "extract-here" "Извлечь в текущую папку" "--extract-here" "$MIMES_ALL"
action_file "extract-to"   "Извлечь файлы..." "--extract-to"  "$MIMES_ALL"
action_file "extract-folder" "Извлечь в новую папку" "--extract-folder" "$MIMES_ALL"
action_file "compress"     "Добавить в архив..." "--add"     "*/*"
# The submenu that gathers them, so the four do not sit loose in the menu.
write_file "${DATA_DIR}/file-manager/actions/linrar-menu.desktop" 644 <<EOF
[Desktop Entry]
Type=Menu
Name=${APP_NAME}
Icon=${APP_ID}
ItemsList=linrar-extract-here;linrar-extract-to;linrar-extract-folder;linrar-compress;
EOF
ok "действия PCManFM / PCManFM-Qt / SpaceFM"

# -- elementary OS (Pantheon Files): contractor --
#
# Pantheon has no service menus; it asks Contractor what can be done with the
# selection.  One small file per action, and it appears in "Other Actions".
contract() {  # contract <id> <label> <description> <flag> <mimetypes>
    write_file "${DATA_DIR}/contractor/linrar-$1.contract" 644 <<EOF
[Contractor Entry]
Name=$2
Icon=${APP_ID}
Description=$3
MimeType=$5
Exec=${LAUNCHER} $4 %U
EOF
}
contract "extract-here" "Извлечь в текущую папку" \
    "Извлечь этот архив рядом с ним" "--extract-here" "$MIMES_ALL"
contract "extract-to" "Извлечь файлы..." \
    "Извлечь этот архив, спросив куда и как" "--extract-to" "$MIMES_ALL"
contract "extract-folder" "Извлечь в новую папку" \
    "Извлечь этот архив в папку с его именем" "--extract-folder" "$MIMES_ALL"
contract "compress" "Добавить в архив..." \
    "Запаковать выбранное с помощью ${APP_NAME}" "--add" "!inode/directory"
ok "контракты Pantheon Files"

# -- Deepin (dde-file-manager): OEM menu extensions --
dde_menu() {  # dde_menu <id> <label> <flag> <types> <suffixes>
    write_file \
        "${DATA_DIR}/deepin/dde-file-manager/oem-menuextensions/linrar-$1.desktop" \
        644 <<EOF
[Desktop Entry]
Type=Application
Name=$2
Icon=${APP_ID}
Exec=${LAUNCHER} $3 %F
X-DFM-MenuTypes=$4
X-DFM-SupportSuffix=$5
EOF
}
dde_menu "extract-here" "Извлечь в текущую папку" "--extract-here" \
    "SingleFile;MultiFileDirs;" "$SUFFIXES"
dde_menu "extract-to" "Извлечь файлы..." "--extract-to" \
    "SingleFile;MultiFileDirs;" "$SUFFIXES"
dde_menu "extract-folder" "Извлечь в новую папку" "--extract-folder" \
    "SingleFile;MultiFileDirs;" "$SUFFIXES"
dde_menu "compress" "Добавить в архив..." "--add" \
    "SingleFile;MultiFileDirs;SingleDir;" "*"
ok "расширения меню файлового менеджера Deepin"

# -- Krusader: user actions --
#
# Krusader keeps every user action in one XML file, so this merges rather than
# writes, exactly as the Thunar block above does, and keeps a backup.
KRUSADER_ACTIONS="${DATA_DIR}/krusader/useractions.xml"
if have python3; then
    if python3 - "$KRUSADER_ACTIONS" "$LAUNCHER" "$APP_NAME" <<'PYEOF'
import os, shutil, sys, xml.etree.ElementTree as ET

path, launcher, app = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(os.path.dirname(path), exist_ok=True)
if os.path.exists(path):
    shutil.copy2(path, path + ".linrar-backup")
    try:
        tree = ET.parse(path)
        root = tree.getroot()
    except ET.ParseError:
        sys.exit(1)
else:
    root = ET.Element("KrusaderUserActions")
    tree = ET.ElementTree(root)

ACTIONS = [
    ("linrar_extract_here", "Извлечь в текущую папку", "--extract-here",
     "Извлечь выбранные архивы рядом с ними"),
    ("linrar_extract_to", "Извлечь файлы...", "--extract-to",
     "Извлечь выбранные архивы, спросив куда и как"),
    ("linrar_extract_folder", "Извлечь в новую папку", "--extract-folder",
     "Извлечь выбранные архивы в папки с их именами"),
    ("linrar_add", "Добавить в архив...", "--add",
     "Запаковать выбранное"),
]
existing = {action.get("name", "") for action in root.findall("action")}
added = 0
for name, title, flag, tooltip in ACTIONS:
    if name in existing:
        continue
    action = ET.SubElement(root, "action")
    action.set("name", name)
    for tag, text in (
        ("title", f"{app}: {title}"),
        ("tooltip", tooltip),
        ("icon", "linrar"),
        ("category", app),
    ):
        ET.SubElement(action, tag).text = text
    command = ET.SubElement(action, "command")
    command.set("executionmode", "normal")
    # %aList("selected")% expands to every selected file, quoted by Krusader.
    command.text = f'"{launcher}" {flag} %aList("selected")%'
    added += 1
if added:
    tree.write(path, encoding="UTF-8", xml_declaration=True)
PYEOF
    then
        record "$KRUSADER_ACTIONS"
        ok "действия Krusader"
    else
        warn "не удалось обновить useractions.xml Krusader; не тронуто"
    fi
fi

# ------------------------------------------------------- 7. global settings
#
# One file, read by every user's LinRAR before their own, so a machine can be
# set up once.  It is never overwritten: an administrator's edits outlive any
# number of reinstalls.

install_global_config() {
    if [ -f "$GLOBAL_CONFIG_FILE" ]; then
        info "${GLOBAL_CONFIG_FILE} уже существует, оставлен как есть"
        GLOBAL_CONFIG_PRESENT=1
        return 0
    fi
    if ! as_root mkdir -p "$GLOBAL_CONFIG_DIR" "${GLOBAL_CONFIG_DIR}/conf.d" \
            2>/dev/null; then
        warn "не удалось создать ${GLOBAL_CONFIG_DIR}; нужны права администратора"
        return 1
    fi
    if global_config_template | as_root tee "$GLOBAL_CONFIG_FILE" >/dev/null; then
        as_root chmod 644 "$GLOBAL_CONFIG_FILE" 2>/dev/null || true
        record "$GLOBAL_CONFIG_FILE"
        GLOBAL_CONFIG_PRESENT=1
        ok "${GLOBAL_CONFIG_FILE} (все настройки закомментированы)"
        info "дополнительные файлы можно класть в ${GLOBAL_CONFIG_DIR}/conf.d/"
        return 0
    fi
    warn "не удалось записать ${GLOBAL_CONFIG_FILE}"
    return 1
}

GLOBAL_CONFIG_PRESENT=0
if [ "$MODE" = "system" ] || [ "$GLOBAL_CONFIG" = "1" ]; then
    step "Установка общесистемной конфигурации"
    install_global_config || true
elif [ -f "$GLOBAL_CONFIG_FILE" ]; then
    GLOBAL_CONFIG_PRESENT=1
fi

# ---------------------------------------------------------------- 8. caches

step "Обновление баз данных рабочего стола"
if have update-desktop-database; then
    if [ "$MODE" = "system" ]; then as_root update-desktop-database "$APPS_DIR" || true
    else update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true; fi
fi
if have gtk-update-icon-cache; then
    if [ "$MODE" = "system" ]; then
        as_root gtk-update-icon-cache -f -t "${DATA_DIR}/icons/hicolor" >/dev/null 2>&1 || true
    else
        gtk-update-icon-cache -f -t "${DATA_DIR}/icons/hicolor" >/dev/null 2>&1 || true
    fi
fi
if have xdg-mime && [ "$MODE" = "user" ]; then
    # Make LinRAR the default handler for the archive types it owns -- $MIMES
    # and deliberately not $MIMES_ALL.  LinRAR can open a .jar, a .deb and a
    # .docx, and offers to; it does not take them over.
    IFS=';' read -r -a MIME_LIST <<< "$MIMES"
    for mime in "${MIME_LIST[@]}"; do
        [ -n "$mime" ] && xdg-mime default "${APP_ID}.desktop" "$mime" 2>/dev/null || true
    done
    ok "LinRAR теперь обработчик архивов по умолчанию (изменить можно в любое время в файловом менеджере)"
fi
if have kbuildsycoca6; then kbuildsycoca6 >/dev/null 2>&1 || true
elif have kbuildsycoca5; then kbuildsycoca5 >/dev/null 2>&1 || true; fi

# --------------------------------------------------------------- 9. receipt
#
# What was installed, when, and by which copy of the project.  Running this
# script again reads it back and declines; uninstall.sh removes it.  A copy
# goes into the data directory as well, so a --system install is still
# recognised from a fresh clone that has no project-local receipt.

step "Запись об установке"

# linrar/version.py is the one place the version is written down.  It is read
# as text rather than imported: this has to work before PyQt6 is guaranteed to
# be importable, and a sed cannot fail the way an interpreter can.
APP_VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' \
    "${APP_DIR}/linrar/version.py" | head -1)"
[ -n "$APP_VERSION" ] || APP_VERSION="unknown"

# Which build, as distinct from which version.  A folder unpacked from a
# release tarball carries the stamp tools/package.sh wrote; a clone does not,
# so fall back to the checkout's own commit.  Either way this is what tells an
# updater whether the installed copy is the published 2.1.0 or someone's
# working tree that calls itself 2.1.0.
APP_BUILD=""
if [ -f "${APP_DIR}/linrar/_build.py" ]; then
    # Guarded by the -f above and closed with a || true: this script runs under
    # `set -e` with pipefail, so a sed that cannot open its input would take
    # the whole install down one line before the receipt is written -- and an
    # install with no receipt is one uninstall.sh cannot reverse.
    APP_BUILD="$(sed -n 's/^ *"commit": "\([0-9a-fA-F]\{7,40\}\)".*/\1/p' \
        "${APP_DIR}/linrar/_build.py" | head -1 || true)"
fi
if [ -z "$APP_BUILD" ] && have git; then
    APP_BUILD="$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null || true)"
fi

receipt_body() {
    printf '# %s installation receipt, written by install.sh.\n' "$APP_NAME"
    printf '# Remove it with ./uninstall.sh, not by hand.\n'
    printf 'app=%s\n'      "$APP_NAME"
    printf 'version=%s\n'  "$APP_VERSION"
    if [ -n "$APP_BUILD" ]; then
        printf 'build=%s\n' "$APP_BUILD"
    fi
    printf 'mode=%s\n'     "$MODE"
    printf 'date=%s\n'     "$(date '+%Y-%m-%d %H:%M:%S %z')"
    printf 'user=%s\n'     "$(id -un)"
    printf 'host=%s\n'     "$(uname -n)"
    printf 'arch=%s\n'     "$ARCH"
    printf 'project=%s\n'  "$APP_DIR"
    printf 'launcher=%s\n' "$LAUNCHER"
    printf 'desktop=%s\n'  "$DESKTOP_FILE"
    printf 'manifest=%s\n' "$MANIFEST"
    printf 'venv=%s\n'     "$VENV"
    if [ "$GLOBAL_CONFIG_PRESENT" = "1" ]; then
        printf 'global_config=%s\n' "$GLOBAL_CONFIG_FILE"
        if have sha256sum; then
            # Recorded so uninstall.sh can tell a file an administrator has
            # edited from the untouched template it installed.
            printf 'global_config_sha256=%s\n' \
                "$(sha256sum "$GLOBAL_CONFIG_FILE" 2>/dev/null | cut -d' ' -f1)"
        fi
    fi
}

# In the project folder, which is always writable by whoever runs this.
if receipt_body > "${RECEIPT}.tmp" 2>/dev/null && mv "${RECEIPT}.tmp" "$RECEIPT"
then
    ok "$RECEIPT"
else
    rm -f "${RECEIPT}.tmp"
    warn "не удалось записать ${RECEIPT}; вторая установка не узнает об этой"
fi

# And beside the rest of the installed data.  Best effort: without it the
# installer simply falls back to looking for the launcher.
DATA_RECEIPT="${DATA_DIR}/${APP_ID}/${RECEIPT_NAME}"
if receipt_body | write_file "$DATA_RECEIPT" 644 2>/dev/null; then
    ok "$DATA_RECEIPT"
else
    warn "не удалось записать ${DATA_RECEIPT}; записи проекта достаточно"
fi

mv "${MANIFEST}.tmp" "$MANIFEST"

# --------------------------------------------------------------- 10. check

step "Проверка, что всё действительно запускается"
# Through the launcher, from an unrelated directory, with the kind of bare
# environment the application menu hands a process, the same way the desktop
# will start it.  Testing the interpreter directly would miss anything the
# launcher itself gets wrong.
CHECK_OUT="$(cd / && env -i HOME="$HOME" PATH=/usr/bin:/bin \
    QT_QPA_PLATFORM=offscreen "$LAUNCHER" --version 2>&1)" && CHECK_OK=1 || CHECK_OK=0
if [ "$CHECK_OK" = "1" ]; then
    info "${CHECK_OUT}"
    if (cd / && env -i HOME="$HOME" PATH=/usr/bin:/bin \
            QT_QPA_PLATFORM=offscreen "$LAUNCHER" --self-test) >/dev/null 2>&1
    then
        ok "LinRAR запускается из чистого окружения, и его окно строится"
    else
        warn "LinRAR запускается, но окно не построилось; запустите 'linrar', чтобы увидеть причину"
    fi
else
    printf '%s\n' "$CHECK_OUT" | tail -3 | while IFS= read -r line; do
        warn "$line"
    done
    case "$CHECK_OUT" in
        *libGL*)        warn "установите OpenGL runtime вашего дистрибутива (libgl1 / mesa-libGL)" ;;
        *xcb*)          warn "установите библиотеку xcb-cursor (libxcb-cursor0 / xcb-util-cursor)" ;;
        *PyQt6*)        warn "PyQt6 не установился; попробуйте: ${VENV}/bin/pip install PyQt6" ;;
    esac
    warn "LinRAR установлен, но не удалось запустить; исправьте выше и попробуйте 'linrar'"
fi

# ---------------------------------------------------------------- done

MISSING=""
for tool in unrar rar 7z 7zz zip; do
    have "$tool" || MISSING="${MISSING} ${tool}"
done
case "$MISSING" in
    *7z*7zz*) : ;;   # one of the two is enough
    *) MISSING="$(printf '%s' "$MISSING" | sed 's/ 7zz//; s/ 7z//')" ;;
esac

printf '\n%s%s установлен.%s\n\n' "$C_OK$C_BOLD" "$APP_NAME" "$C_OFF"
info "запуск:            ${APP_ID}"
info "или из меню:    Приложения > Утилиты > LinRAR"
info "правый клик по файлу: Извлечь в текущую папку / Извлечь файлы... / Извлечь в новую папку / Добавить в архив..."
printf '\n'
info "ваши настройки:     ${XDG_CONFIG_HOME:-$HOME/.config}/LinRAR/linrar.conf"
if [ "$GLOBAL_CONFIG_PRESENT" = "1" ]; then
    info "для всех пользователей:    ${GLOBAL_CONFIG_FILE}"
    info "                   (и ${GLOBAL_CONFIG_DIR}/conf.d/*.conf)"
else
    info "для всех пользователей:    sudo ./install.sh --global-config  записывает"
    info "                   ${GLOBAL_CONFIG_FILE}"
fi
info "проверить оба:   ${APP_ID} --config-info"
if [ -n "$MISSING" ]; then
    printf '\n'
    warn "всё ещё отсутствуют:${MISSING}"
    warn "откройте LinRAR и используйте подсвеченную кнопку Зависимости на панели"
fi
printf '\n%sустановили по ошибке ещё раз? этот скрипт теперь об этом говорит и останавливается.%s\n' \
    "$C_DIM" "$C_OFF"
printf '%sудалить всё обратно: ./uninstall.sh%s\n\n' "$C_DIM" "$C_OFF"
