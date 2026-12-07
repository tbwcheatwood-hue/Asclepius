#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Copper EQ - uninstaller
#
# Removes the application, its launcher, desktop entry, icon, optional
# systemd --user unit and the generated filter-chain fragment, and routes the
# default sink back to a physical device so audio keeps working.
#
#   ./uninstall.sh              remove the app, keep ~/.config/copper-eq
#   ./uninstall.sh --keep-venv  keep ~/.local/share/copper-eq/venv
#   ./uninstall.sh --purge      also remove ~/.config/copper-eq (presets!)
#   ./uninstall.sh --dry-run    print every action, change nothing
# ---------------------------------------------------------------------------
set -euo pipefail

PACKAGE_NAME="copper-eq"
APP_NAME="Copper EQ"
SINK_PREFIX="copper_eq"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd -P)"

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN_HOME="${XDG_BIN_HOME:-$HOME/.local/bin}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"

APP_DATA_DIR="$DATA_HOME/$PACKAGE_NAME"
VENV_DIR="$APP_DATA_DIR/venv"
LAUNCHER="$BIN_HOME/$PACKAGE_NAME"
DESKTOP_FILE="$DATA_HOME/applications/$PACKAGE_NAME.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/$PACKAGE_NAME.svg"
ICON_THEME_DIR="$DATA_HOME/icons/hicolor"
UNIT_DIR="$CONFIG_HOME/systemd/user"
UNIT_FILE="$UNIT_DIR/${PACKAGE_NAME}-chain.service"
APP_CONFIG_DIR="$CONFIG_HOME/$PACKAGE_NAME"
FRAGMENT_FILE="$CONFIG_HOME/pipewire/filter-chain.conf.d/eq-sink.conf"

DRY_RUN=false
PURGE=false
KEEP_VENV=false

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
$APP_NAME uninstaller

Usage: $(basename -- "$0") [options]

Options:
  --keep-venv    keep $VENV_DIR
  --purge        also delete $APP_CONFIG_DIR (presets and settings)
  --dry-run      print the actions without changing anything
  -h, --help     show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --keep-venv) KEEP_VENV=true ;;
        --purge)     PURGE=true ;;
        --dry-run)   DRY_RUN=true ;;
        -h|--help)   usage; exit 0 ;;
        *)           die "unknown option: $1 (try --help)" ;;
    esac
    shift
done

remove_service() {
    step "Removing the Copper EQ service"
    if [ -f "$UNIT_FILE" ]; then
        if ! $DRY_RUN && command -v systemctl >/dev/null 2>&1; then
            systemctl --user disable --now "${PACKAGE_NAME}-chain.service" >/dev/null 2>&1 || true
        fi
        run rm -f "$UNIT_FILE"
        if ! $DRY_RUN && command -v systemctl >/dev/null 2>&1; then
            systemctl --user daemon-reload >/dev/null 2>&1 || true
        fi
        ok "removed $UNIT_FILE"
    else
        info "no Copper EQ unit installed"
    fi
}

remove_fragment() {
    step "Removing the filter-chain fragment"
    if [ -f "$FRAGMENT_FILE" ]; then
        run rm -f "$FRAGMENT_FILE"
        ok "removed $FRAGMENT_FILE"
    else
        info "no fragment at $FRAGMENT_FILE"
    fi

    if $DRY_RUN; then
        info "[dry-run] would restart filter-chain.service if it is running"
        return 0
    fi
    if command -v systemctl >/dev/null 2>&1 &&
        systemctl --user is-active --quiet filter-chain.service 2>/dev/null; then
        if systemctl --user restart filter-chain.service >/dev/null 2>&1; then
            info "restarted filter-chain.service so the virtual sink is unloaded"
        else
            warn "could not restart filter-chain.service"
        fi
    fi
}

restore_default_sink() {
    step "Restoring the default audio sink"
    if ! command -v pactl >/dev/null 2>&1; then
        warn "pactl not available; set the default output manually"
        return 0
    fi

    local current
    current="$(pactl get-default-sink 2>/dev/null || true)"
    if [ -z "${current:-}" ]; then
        warn "could not read the current default sink"
        return 0
    fi

    case "$current" in
        "${SINK_PREFIX}"*)
            ;;
        *)
            info "default sink is '$current' - nothing to restore"
            return 0
            ;;
    esac

    local replacement
    replacement="$(pactl list short sinks 2>/dev/null |
        awk -v skip="^${SINK_PREFIX}" '$2 !~ skip { print $2; exit }' || true)"
    if [ -z "${replacement:-}" ]; then
        warn "no hardware sink available to restore to; pick one in your sound settings"
        return 0
    fi

    info "moving the default from '$current' back to '$replacement'"
    if $DRY_RUN; then
        info "[dry-run] would run: pactl set-default-sink $replacement"
        info "[dry-run] would move every sink-input to $replacement"
        return 0
    fi

    pactl set-default-sink "$replacement" >/dev/null 2>&1 ||
        warn "could not set the default sink to $replacement"

    local input_id
    while read -r input_id _rest; do
        [ -n "${input_id:-}" ] || continue
        pactl move-sink-input "$input_id" "$replacement" >/dev/null 2>&1 || true
    done < <(pactl list short sink-inputs 2>/dev/null | awk '{ print $1 }' || true)

    ok "default sink restored to $replacement"
}

remove_files() {
    step "Removing application files"
    if [ -L "$LAUNCHER" ] || [ -f "$LAUNCHER" ]; then
        run rm -f "$LAUNCHER"
        ok "removed $LAUNCHER"
    else
        info "no launcher at $LAUNCHER"
    fi

    if [ -f "$DESKTOP_FILE" ]; then
        run rm -f "$DESKTOP_FILE"
        ok "removed $DESKTOP_FILE"
    fi

    if [ -f "$ICON_FILE" ]; then
        run rm -f "$ICON_FILE"
        ok "removed $ICON_FILE"
        if ! $DRY_RUN && command -v gtk-update-icon-cache >/dev/null 2>&1; then
            gtk-update-icon-cache -f -t "$ICON_THEME_DIR" >/dev/null 2>&1 || true
        fi
    fi

    if $KEEP_VENV; then
        info "keeping $VENV_DIR (--keep-venv)"
    elif [ -d "$APP_DATA_DIR" ]; then
        run rm -rf "$APP_DATA_DIR"
        ok "removed $APP_DATA_DIR"
    else
        info "no application data at $APP_DATA_DIR"
    fi

    if $PURGE; then
        if [ -d "$APP_CONFIG_DIR" ]; then
            run rm -rf "$APP_CONFIG_DIR"
            ok "removed $APP_CONFIG_DIR (presets and settings)"
        fi
    else
        info "kept $APP_CONFIG_DIR (use --purge to delete presets and settings)"
    fi
}

print_summary() {
    step "Done"
    if $DRY_RUN; then
        cat <<EOF
    Dry run complete: nothing was changed.
    Configuration on disk: $APP_CONFIG_DIR
EOF
        return 0
    fi
    cat <<EOF
    The virtual sink is gone and audio is back on your hardware output.
    Configuration left on disk: $APP_CONFIG_DIR
    Reinstall with: $SCRIPT_DIR/install.sh
EOF
}

main() {
    printf '%s uninstaller\n' "$APP_NAME"
    if $DRY_RUN; then
        info "dry run: nothing will be changed"
    fi
    remove_service
    remove_fragment
    restore_default_sink
    remove_files
    print_summary
}

main "$@"
