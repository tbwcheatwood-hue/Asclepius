#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Copper EQ - installer
#
# Installs the application into a private virtualenv, adds a desktop entry and
# makes sure a PipeWire filter-chain daemon is available to host the equalizer.
#
#   ./install.sh                install (checks apt packages first)
#   ./install.sh --no-apt       skip the apt dependency check
#   ./install.sh --no-service   do not install or enable a systemd --user unit
#   ./install.sh --dry-run      print every action, change nothing
#
# This script never runs sudo.  When packages are missing it prints the exact
# apt-get command and exits with status 1 so the user stays in control.
# ---------------------------------------------------------------------------
set -euo pipefail

PACKAGE_NAME="copper-eq"
APP_NAME="Copper EQ"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd -P)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN_HOME="${XDG_BIN_HOME:-$HOME/.local/bin}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"

VENV_DIR="$DATA_HOME/$PACKAGE_NAME/venv"
LAUNCHER="$BIN_HOME/$PACKAGE_NAME"
DESKTOP_DIR="$DATA_HOME/applications"
DESKTOP_FILE="$DESKTOP_DIR/$PACKAGE_NAME.desktop"
ICON_THEME_DIR="$DATA_HOME/icons/hicolor"
ICON_DIR="$ICON_THEME_DIR/scalable/apps"
ICON_FILE="$ICON_DIR/$PACKAGE_NAME.svg"
UNIT_DIR="$CONFIG_HOME/systemd/user"
UNIT_FILE="$UNIT_DIR/${PACKAGE_NAME}-chain.service"
DISTRO_UNIT="/usr/lib/systemd/user/filter-chain.service"
APP_CONFIG_DIR="$CONFIG_HOME/$PACKAGE_NAME"
PRESET_DIR="$APP_CONFIG_DIR/presets"
FRAGMENT_FILE="$CONFIG_HOME/pipewire/filter-chain.conf.d/eq-sink.conf"

APT_PACKAGES=(
    pipewire-bin
    pipewire-pulse
    python3
    python3-venv
    libgl1
    libegl1
    libxkbcommon0
    libdbus-1-3
    libfontconfig1
    libxcb-cursor0
)

DRY_RUN=false
SKIP_APT=false
SKIP_SERVICE=false

if [ -t 1 ]; then
    C_STEP=$'\033[1;33m'
    C_OK=$'\033[0;32m'
    C_WARN=$'\033[0;33m'
    C_ERR=$'\033[0;31m'
    C_OFF=$'\033[0m'
else
    C_STEP=''
    C_OK=''
    C_WARN=''
    C_ERR=''
    C_OFF=''
fi

step() { printf '\n%s==>%s %s\n' "$C_STEP" "$C_OFF" "$*"; }
info() { printf '    %s\n' "$*"; }
ok()   { printf '    %s%s%s\n' "$C_OK" "$*" "$C_OFF"; }
warn() { printf '    %s! %s%s\n' "$C_WARN" "$*" "$C_OFF" >&2; }
die()  { printf '\n%sError:%s %s\n' "$C_ERR" "$C_OFF" "$*" >&2; exit 1; }

run() {
    if $DRY_RUN; then
        printf '    [dry-run] %s\n' "$*"
        return 0
    fi
    "$@"
}

usage() {
    cat <<EOF
$APP_NAME installer

Usage: $(basename -- "$0") [options]

Options:
  --no-apt       skip the apt package check
  --no-service   do not install or enable a systemd --user unit
  --dry-run      print the actions without changing anything
  -h, --help     show this help

Installs into:
  virtualenv  $VENV_DIR
  launcher    $LAUNCHER
  presets     $PRESET_DIR
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --no-apt)     SKIP_APT=true ;;
        --no-service) SKIP_SERVICE=true ;;
        --dry-run)    DRY_RUN=true ;;
        -h|--help)    usage; exit 0 ;;
        *)            die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

check_environment() {
    step "Checking the environment"
    [ -f "$SCRIPT_DIR/pyproject.toml" ] || die "pyproject.toml not found next to this script ($SCRIPT_DIR)"
    info "repository : $SCRIPT_DIR"
    info "config     : $APP_CONFIG_DIR"
    if command -v "$PYTHON_BIN" >/dev/null 2>&1; then
        if "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
            ok "python     : $("$PYTHON_BIN" --version 2>&1)"
        else
            warn "$("$PYTHON_BIN" --version 2>&1) is too old; Copper EQ needs Python 3.11 or newer"
        fi
    else
        warn "$PYTHON_BIN not found in PATH"
    fi
    if command -v pipewire >/dev/null 2>&1; then
        ok "pipewire   : $(pipewire --version 2>/dev/null | head -n 1 || echo present)"
    else
        warn "pipewire not found in PATH; the equalizer cannot run without it"
    fi
}

check_packages() {
    step "Checking system packages"
    if $SKIP_APT; then
        info "skipped (--no-apt)"
        return 0
    fi
    if ! command -v dpkg >/dev/null 2>&1; then
        warn "dpkg not available, cannot verify distribution packages"
        return 0
    fi

    local missing=()
    local pkg
    for pkg in "${APT_PACKAGES[@]}"; do
        dpkg -s "$pkg" >/dev/null 2>&1 || missing+=("$pkg")
    done

    if [ ${#missing[@]} -eq 0 ]; then
        ok "all runtime packages are installed"
        return 0
    fi

    warn "missing packages: ${missing[*]}"
    printf '    sudo apt-get install -y %s\n' "${missing[*]}" >&2
    if $DRY_RUN; then
        warn "dry run: not failing on missing packages"
        return 0
    fi
    die "install the packages above, then re-run this script (or pass --no-apt)"
}

install_application() {
    step "Installing the application"
    if $DRY_RUN; then
        info "[dry-run] would create $VENV_DIR"
        info "[dry-run] would run: $VENV_DIR/bin/python -m pip install --upgrade $SCRIPT_DIR"
        info "[dry-run] would link $LAUNCHER -> $VENV_DIR/bin/$PACKAGE_NAME"
        return 0
    fi

    mkdir -p "$DATA_HOME/$PACKAGE_NAME"
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        info "creating virtualenv $VENV_DIR"
        "$PYTHON_BIN" -m venv "$VENV_DIR" ||
            die "could not create the virtualenv (is python3-venv installed?)"
    else
        info "reusing virtualenv $VENV_DIR"
    fi

    "$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip ||
        warn "could not upgrade pip, continuing with the bundled version"
    "$VENV_DIR/bin/python" -m pip install --quiet --upgrade "$SCRIPT_DIR" ||
        die "pip could not install the application"

    [ -x "$VENV_DIR/bin/$PACKAGE_NAME" ] || die "pip did not create the $PACKAGE_NAME launcher"

    mkdir -p "$BIN_HOME"
    ln -sfn "$VENV_DIR/bin/$PACKAGE_NAME" "$LAUNCHER"
    ok "application installed in $VENV_DIR"
    ok "launcher: $LAUNCHER"
}

install_desktop_entry() {
    step "Installing the desktop entry and icon"
    if $DRY_RUN; then
        info "[dry-run] would install $ICON_FILE"
        info "[dry-run] would write $DESKTOP_FILE (Exec=$LAUNCHER)"
        return 0
    fi

    mkdir -p "$ICON_DIR" "$DESKTOP_DIR"
    install -m 644 "$SCRIPT_DIR/src/copper_eq/resources/copper-eq.svg" "$ICON_FILE"
    sed -e "s|^Exec=.*|Exec=$LAUNCHER|" \
        -e "s|^Icon=.*|Icon=$ICON_FILE|" \
        "$SCRIPT_DIR/desktop/copper-eq.desktop" >"$DESKTOP_FILE"
    chmod 644 "$DESKTOP_FILE"

    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -f -t "$ICON_THEME_DIR" >/dev/null 2>&1 || true
    fi
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
    fi
    ok "desktop entry: $DESKTOP_FILE"
}

install_service() {
    step "Setting up the PipeWire filter-chain daemon"
    if $SKIP_SERVICE; then
        info "skipped (--no-service)"
        return 0
    fi

    if [ -f "$DISTRO_UNIT" ]; then
        info "using the distribution unit: $DISTRO_UNIT"
        if $DRY_RUN; then
            info "[dry-run] would enable and start filter-chain.service"
        elif command -v systemctl >/dev/null 2>&1; then
            if systemctl --user enable --now filter-chain.service >/dev/null 2>&1; then
                ok "filter-chain.service is enabled and running"
            else
                warn "could not enable filter-chain.service; start it with: systemctl --user start filter-chain.service"
            fi
        else
            warn "systemctl not found; start a filter-chain daemon manually"
        fi
        return 0
    fi

    info "no distribution unit found, installing the fallback"
    run mkdir -p "$UNIT_DIR"
    if $DRY_RUN; then
        info "[dry-run] would install $UNIT_FILE and enable ${PACKAGE_NAME}-chain.service"
        return 0
    fi

    install -m 644 "$SCRIPT_DIR/systemd/copper-eq-chain.service" "$UNIT_FILE"
    if command -v systemctl >/dev/null 2>&1; then
        systemctl --user daemon-reload >/dev/null 2>&1 || warn "systemctl --user daemon-reload failed"
        if systemctl --user enable --now "${PACKAGE_NAME}-chain.service" >/dev/null 2>&1; then
            ok "${PACKAGE_NAME}-chain.service is enabled and running"
        else
            warn "could not enable ${PACKAGE_NAME}-chain.service"
        fi
    else
        warn "systemctl not found; the unit was installed but not enabled"
    fi
}

seed_presets() {
    step "Preparing the configuration directory"
    run mkdir -p "$PRESET_DIR"
    run chmod 700 "$APP_CONFIG_DIR" "$PRESET_DIR"

    if [ -f "$PRESET_DIR/Flat.json" ]; then
        info "preset Flat.json already present"
        return 0
    fi
    if $DRY_RUN; then
        info "[dry-run] would write $PRESET_DIR/Flat.json"
        return 0
    fi

    cat >"$PRESET_DIR/Flat.json" <<'JSON'
{
  "version": 1,
  "name": "Flat",
  "bands": [],
  "preamp": 0.0,
  "auto_gain": true,
  "limiter": false,
  "bypass": false,
  "channel_mode": "stereo",
  "view": "parametric",
  "graphic_size": 10
}
JSON
    chmod 600 "$PRESET_DIR/Flat.json"
    ok "preset: $PRESET_DIR/Flat.json"
}

print_summary() {
    step "Done"
    cat <<EOF
    launcher   : $LAUNCHER
    virtualenv : $VENV_DIR
    presets    : $PRESET_DIR
    chain conf : $FRAGMENT_FILE (written by the app)

    Start the equalizer : $PACKAGE_NAME
    Undo the install    : $SCRIPT_DIR/uninstall.sh

    If audio stops, use "Panic / Restore Audio" in the app or run
    uninstall.sh, which routes the default sink back to your hardware.
EOF
    case ":$PATH:" in
        *":$BIN_HOME:"*) ;;
        *) warn "$BIN_HOME is not in PATH; add it to start $PACKAGE_NAME from a terminal" ;;
    esac
}

main() {
    printf '%s installer\n' "$APP_NAME"
    if $DRY_RUN; then
        info "dry run: nothing will be changed"
    fi
    check_environment
    check_packages
    install_application
    install_desktop_entry
    install_service
    seed_presets
    print_summary
}

main "$@"
