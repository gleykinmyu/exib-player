# exib-player

Управление выставочным видео: админка (nginx + статика), API плеера (Python), вывод через **mpv/HDMI** на Linux или **браузерный preview** в Docker.

## Быстрый старт (Docker Desktop)

**Требования:** Docker Desktop на Windows 11 с **Linux containers** (бэкенд WSL2). macOS/Linux — аналогично.

```powershell
cd c:\GitHub\exib-player
copy .env.example .env   # опционально
docker compose up -d --build
```

| URL | Назначение |
|-----|------------|
| http://localhost:8081 | Админка (логин) |
| http://localhost:8081/output.html | Экран выставки в браузере (fullscreen на мониторе зала) |
| http://localhost:8080 | Пульт зала (desk), порт задаётся `DESK_PORT` |

На **Windows в Docker** mpv/HDMI недоступен — основной путь показа: **output.html** (звук и видео в браузере, опрос `/api/status`, медиа с `/media/…`).

### Данные (volume `exib_data`)

В обоих контейнерах общий том смонтирован как `/data`:

| Путь в контейнере | Содержимое |
|-------------------|------------|
| `/data/media` | Видео и изображения |
| `/data/persist/exib` | `auth.json`, `config.json`, `access.json`, … |
| `/data/run` | `credentials.txt`, сокет mpv, логи (player) |

Шаблон настроек зала в образе: `/app/config.json` (из `config.json.example`).

**Подложить свои файлы:** скопируйте медиа в named volume:

```powershell
docker compose up -d
docker run --rm -v exib-player_exib_data:/data -v ${PWD}/my-media:/src alpine sh -c "cp -a /src/. /data/media/"
```

Или замените в `compose.yaml` том на bind-mount `./data:/data` и положите файлы в `./data/media`.

### Учётные записи

При первом запуске, если нет `auth.json` в persist, API создаёт пользователя `admin` и пишет пароль в **`/data/run/credentials.txt`**:

```powershell
docker compose logs player
```

### Логи и обслуживание

```powershell
docker compose logs -f player
docker compose logs -f admin
docker compose ps
docker compose down
docker compose up -d --build   # обновление после git pull
```

## Режимы воспроизведения (`EXIB_MPV_MODE`)

| ОС / среда | Рекомендуемый режим | Вывод |
|------------|---------------------|--------|
| Windows, Docker Desktop | `browser` (по умолчанию в compose) | output.html + виртуальное состояние play в API |
| Linux bare metal (Raspberry Pi и т.п.) | `auto` или `drm` | mpv на HDMI, DRM |
| Linux Docker + GPU | `auto` или `drm` + проброс `/dev/dri` (не в базовом compose) | mpv в контейнере |

- **`drm`** — запуск mpv с GPU/HDMI (как на продакшене).
- **`browser`** — без процесса mpv; API отражает play/stop для preview в браузере.
- **`auto`** — drm, если есть `/dev/dri` и исполняемый `mpv`, иначе browser.

Переменные окружения (см. `app/env_paths.py`): `EXIB_ROOT`, `EXIB_PERSIST`, `EXIB_MEDIA_DIR`, `EXIB_RUN_DIR`, `EXIB_BIND_HOST`, `EXIB_API_PORT`, `EXIB_SKIP_NGINX_SYNC`, `EXIB_MPV_MODE`.

## Bare metal (без Docker)

Как раньше: monolith `python app/api.py` на `127.0.0.1:8765`, nginx на хосте (:8081 админка). Пути по умолчанию `/opt/exib-player`, persist `/persist/exib` при смонтированном разделе.

## Ограничения Windows / Docker

- Нет вывода на физический HDMI через mpv в Docker Desktop.
- USB-автомонт и `sync_nginx`/`exib-apply-desk-port` на хосте не используются; порт desk задаётся `DESK_PORT` в compose и шаблоне nginx.