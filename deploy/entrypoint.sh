#!/usr/bin/env bash
# Запуск Caddy снаружи и uvicorn только на loopback.
set -euo pipefail

# Volume приходит root-owned (Fly/Docker). Root нужен только для chown;
# дальше Caddy и uvicorn работают от uid 10001.
if [ "$(id -u)" = "0" ]; then
	mkdir -p /data /app/gtk
	chown -R 10001:10001 /data /app/gtk
	exec setpriv --reuid=10001 --regid=10001 --clear-groups "$0" "$@"
fi

PORT="${PORT:-8080}"
export PORT
export HOME="${HOME:-/data}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-/data/caddy/data}"
export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-/data/caddy/config}"

# Render сообщает публичное имя отдельной переменной; явный MP_ALLOWED_HOSTS
# имеет приоритет. Без имени публичный Host не пройдёт TrustedHostMiddleware.
if [ -z "${MP_ALLOWED_HOSTS:-}" ] && [ -n "${RENDER_EXTERNAL_HOSTNAME:-}" ]; then
	MP_ALLOWED_HOSTS="$RENDER_EXTERNAL_HOSTNAME"
fi
export MP_ALLOWED_HOSTS="${MP_ALLOWED_HOSTS:-}"

mkdir -p "$XDG_DATA_HOME" "$XDG_CONFIG_HOME"

if [ "${MP_BOOTSTRAP_SEED:-0}" = "1" ] && [ ! -f /data/mp.db ]; then
	seed_file="${MP_SEED_BUNDLE:-data/seed/acceptance-bundle.json}"
	if [ ! -f "$seed_file" ]; then
		echo "entrypoint: нет seed-файла $seed_file" >&2
		exit 1
	fi
	echo "entrypoint: демонстрационный seed $seed_file"
	if ! mp recipes import-bundle --file "$seed_file"; then
		echo "entrypoint: seed не импортирован, удаляю неполную базу" >&2
		rm -f /data/mp.db /data/mp.db-wal /data/mp.db-shm
		exit 1
	fi
fi

caddy run --config /app/deploy/Caddyfile --adapter caddyfile &
caddy_pid=$!
sleep 1
if ! kill -0 "$caddy_pid" 2>/dev/null; then
	echo "entrypoint: Caddy не запустился" >&2
	exit 1
fi

exec mp serve --host 127.0.0.1 --port 8000
