# Инвентаризация exib-player (снимок с устройства)

## Процессы

- `python3 /opt/exib-player/api.py` → `127.0.0.1:8765`
- `nginx` → `:8081` (admin), `:1301` (desk)
- `mpv` — дочерний процесс API при воспроизведении

## Python-модули (`app/`)

| Модуль | Роль |
|--------|------|
| `api.py` | HTTP API, systemd entrypoint |
| `player.py` | mpv, геометрия, GLSL hooks в `run/` |
| `auth.py` | Сессии, Bearer token |
| `access.py` | Порт пульта |
| `hoststats.py` | CPU/RAM/eth0 |
| `net.py` | nmcli |
| `usb.py` | USB mount `/media/exib`, RS232 |
| `projector.py` | Serial проектор |

## API (основные маршруты)

Публичные с пульта (nginx desk): `GET /api/desk`, `POST /api/play`, `POST /api/stop`, `POST /api/projector/power`.

Админка (после auth): `/api/status`, `/api/files`, `/api/upload`, `/api/geometry`, `/api/network`, `/api/usb`, `/api/projector`, `/api/logs`, `/api/access`, …

## Пути данных

| Путь | Содержимое |
|------|------------|
| `/persist/exib/` | auth, config, access, projector |
| `/persist/nm/` | bind → NM connections |
| `/media/exib/<label>/exib/` | медиа и журнал с USB |
| `/opt/exib-player/run/` | mpv IPC, shaders, events |

## systemd

- `exib-player.service`
- `exib-persist-seed.service`
- `exib-usb-scan.service` (udev)
- `nginx.service`

## sudo (user exib)

`nmcli`, `hostnamectl`, `rfkill`, `usb.py --scan`, `exib-apply-desk-port`