#!/bin/bash
# Install a reviewed copy outside the checkout. Run as alexander, not root.
set -euo pipefail
export PATH=/usr/bin:/bin GIT_TERMINAL_PROMPT=0
unset CDPATH
umask 077
[[ $(id -un) == alexander && $# == 1 && $1 =~ ^[a-f0-9]{40}$ ]] || exit 64
target=$1
cd /home/alexander/cubico-ai-assistant
exec 9>/home/alexander/.cubico-deploy.lock
flock -n 9
[[ $(git symbolic-ref --quiet --short HEAD) == main ]]
[[ -z $(git status --porcelain --untracked-files=no) ]]
previous=$(git rev-parse HEAD)
timeout 45 git fetch --no-tags origin refs/heads/main
[[ $(git rev-parse FETCH_HEAD) == "$target" ]]
git merge-base --is-ancestor "$previous" "$target"

healthy() {
    local pid body
    pid=$(pm2 pid cubico-bot) || return 1
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    ss -H -ltnp 'sport = :8000' | grep -F "pid=$pid," >/dev/null || return 1
    body=$(curl -fsS --max-time 2 http://127.0.0.1:8000/) || return 1
    python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("status") != "ok")' <<< "$body"
}
wait_healthy() {
    local attempt
    for attempt in {1..15}; do
        healthy && return 0
        sleep 2
    done
    return 1
}
healthy
if [[ $target == "$previous" ]]; then
    echo "Bruno ya está en $target"
    exit 0
fi
# Dependency and schema changes require a separate deployment plan.
if ! git diff --quiet "$previous" "$target" -- 'requirements*.txt' pyproject.toml poetry.lock uv.lock Pipfile Pipfile.lock migrations alembic; then
    echo "El cambio requiere un despliegue manual" >&2
    exit 65
fi
git -c core.hooksPath=/dev/null merge --ff-only --no-overwrite-ignore "$target"
if pm2 restart cubico-bot && wait_healthy; then
    echo "Bruno responde en $target"
    exit 0
fi
echo "Falló la comprobación; restaurando $previous" >&2
if git reset --keep "$previous" && pm2 restart cubico-bot && wait_healthy; then
    echo "Bruno restaurado en $previous" >&2
else
    echo "No se pudo verificar la restauración; revisar por Termius" >&2
fi
exit 1
