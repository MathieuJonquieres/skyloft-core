#!/bin/sh
# Install Skyloft on this machine and start it. Safe to run again: it updates and restarts.
#
#   ./install.sh                                     from a clone: builds the image here
#   curl -LsSf <address of this file> | sh           from the published release
#
#   --dir DIR        where the instance lives (default: ~/skyloft)
#   --yes            no question: this machine only, and Docker installed if missing
#   -- OPTIONS       options for `skyloft init`, e.g. -- --listen 192.168.1.20
#
# It installs Docker (Debian, Ubuntu; asks first), uv and the `skyloft` command, then runs
# `skyloft init` and `skyloft start`. sudo is used for Docker only.
set -eu

REPOSITORY="https://github.com/MathieuJonquieres/skyloft-core"

say() { printf '\n== %s\n' "$*"; }
fail() { printf 'error: %s\n' "$1" >&2; [ -z "${2:-}" ] || printf '  hint: %s\n' "$2" >&2; exit 1; }

# The script itself may come from a pipe: questions go to the terminal.
has_terminal() { [ "$yes" = no ] && (: </dev/tty) 2>/dev/null; }

confirm() {
    [ "$yes" = no ] || return 0
    has_terminal || fail "$1 needs an answer, and there is no terminal" "add --yes"
    printf '%s [Y/n] ' "$1" >/dev/tty
    read -r answer </dev/tty
    case "$answer" in [nN]*) return 1 ;; *) return 0 ;; esac
}

quoted() { for word in "$@"; do printf "'%s' " "$(printf '%s' "$word" | sed "s/'/'\\\\''/g")"; done; }

# A session keeps the groups it started with: `sg` gives the docker group right away.
with_docker() {
    if docker info >/dev/null 2>&1; then "$@"; else sg docker -c "$(quoted "$@")"; fi
}

install_docker() {
    if command -v docker >/dev/null 2>&1; then
        docker compose version >/dev/null 2>&1 ||
            fail "Docker is here without its Compose plugin" "https://docs.docker.com/compose/install/linux/"
    else
        command -v apt-get >/dev/null 2>&1 ||
            fail "Docker is missing" "install it (https://docs.docker.com/engine/install/), then run this again"
        confirm "Docker is missing. Install it with apt (sudo)?" ||
            fail "Skyloft needs Docker" "install it, then run this again"
        packages="docker.io docker-cli docker-compose"
        if grep -q '^ID=ubuntu' /etc/os-release; then packages="docker.io docker-compose-v2"; fi
        sudo apt-get update -qq
        # shellcheck disable=SC2086  # several packages
        sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $packages
    fi
    if ! docker info >/dev/null 2>&1; then
        if ! id -nG "$(id -un)" | tr ' ' '\n' | grep -qx docker; then
            confirm "Let $(id -un) use Docker (sudo; this gives control of the machine)?" ||
                fail "Skyloft needs access to Docker"
            sudo usermod -aG docker "$(id -un)"
        fi
        restart=yes
        with_docker docker info >/dev/null 2>&1 ||
            fail "Docker does not answer" "sudo systemctl start docker, then run this again"
    fi
}

main() {
    dir="$HOME/skyloft" yes=no restart=no
    while [ $# -gt 0 ]; do
        case "$1" in
            --dir) [ $# -ge 2 ] || fail "--dir: missing"; dir=$2; shift 2 ;;
            --yes) yes=yes; shift ;;
            --) shift; break ;;
            *) fail "unknown option: $1" "--dir DIR, --yes, -- OPTIONS" ;;
        esac
    done
    options=$#
    [ "$(uname -s)" = Linux ] || fail "Skyloft runs on Linux" "use a Linux machine or VM"
    [ "$(id -u)" -ne 0 ] || fail "do not run this as root" "use your own account; it asks for sudo when needed"
    case "$dir" in /*) ;; *) dir="$PWD/$dir" ;; esac
    export PATH="$HOME/.local/bin:$PATH"

    # Beside the sources, use them; from a pipe, $0 is only "sh".
    here=""
    if [ -f "$0" ]; then
        here=$(cd "$(dirname "$0")" && pwd)
        [ -f "$here/Dockerfile" ] && [ -f "$here/skyloft/deploy.py" ] || here=""
    fi
    [ "$here" != "$dir" ] || fail "$dir holds the sources" "keep the instance elsewhere: --dir ~/skyloft-data"

    say "Docker"
    install_docker
    docker --version

    say "the skyloft command"
    command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | sh
    if [ -n "$here" ]; then
        uv tool install --quiet --force --reinstall --python 3.13 "$here"
    else
        uv tool install --quiet --force --python 3.13 "skyloft @ git+$REPOSITORY"
    fi
    uv tool update-shell >/dev/null 2>&1 || true
    skyloft version

    if [ -n "$here" ]; then
        say "the image, built from $here"
        with_docker docker build --quiet -t skyloft:local "$here"
        set -- --image skyloft:local "$@"
    fi

    say "the instance, in $dir"
    if [ -f "$dir/skyloft.toml" ]; then
        echo "already set up: its settings are kept"
        if [ -n "$here" ] && ! grep -q '^image = "skyloft:local"' "$dir/skyloft.toml"; then
            echo "it runs a published image, not this clone: \`skyloft update\` gets the latest one"
        fi
    elif [ "$options" -eq 0 ] && has_terminal; then
        skyloft init --ask --dir "$dir" "$@" </dev/tty
    else
        skyloft init --no-ask --dir "$dir" "$@"
    fi

    say "start"
    with_docker skyloft start --dir "$dir"

    printf '\nInstalled in %s. From there: skyloft status, stop, start, logs, doctor.\n' "$dir"
    printf "Only this machine reaches it? From another one: ssh -L 8000:127.0.0.1:8000 %s@THIS-MACHINE,\n" "$(id -un)"
    echo "then open http://localhost:8000 there (skyloft status tells the port)."
    echo "If a line above starts with \`then:\`, run that command now."
    echo "If the skyloft command is not found, open a new terminal."
    if [ "$restart" = yes ]; then
        echo "Restart this machine once: your session and services do not have Docker access yet."
    fi
}

main "$@"
