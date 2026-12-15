# Развёртывание в Docker

## Файлы

| Файл | Назначение |
|------|------------|
| `compose.yaml` | Базовый стек: `player` (API + mpv) + `admin` (nginx) |
| `compose.pi.yaml` | Linux/Pi: `network_mode: host`, `/dev/dri`, D-Bus NetworkManager, `EXIB_MPV_MODE=auto` |
| `compose.bind.yaml` | Том `./data` вместо named volume `exib_data` |
| `Makefile` | Обёртки `make up-pi`, `make down`, … |

## Сервисы (3 контейнера)

| Контейнер | Роль | Порт |
|-----------|------|------|
| **admin** | Статика админки и nginx | `8081`, `DESK_PORT` |
| **host** | Сеть, USB, проектор/RS-232, журнал, логин | `8766` |
| **player** | Только mpv и воспроизведение | `8765` |

- **player** принимает запросы только с заголовком `Authorization: Bearer <EXIB_SERVICE_TOKEN>` (кроме `/api/health`).
- **host** — сессия админки, публичный пульт, и тот же service token для автоматизации с других серверов.
- **admin** подставляет service token при проксировании playback API на player.

Общий том `/data`:

```
/data/media              — медиафайлы
/data/persist/exib       — настройки (config, access, auth)
/data/run                — credentials.txt, mpv.sock, логи
```

При первом старте entrypoint копирует примеры конфигов и демо-видео из образа, если каталоги пусты.

## Переменные (.env)

```env
DESK_PORT=8080
EXIB_MPV_MODE=auto    # Pi; browser — только превью в браузере
```

## Вкладка «Сеть» в админке

Настройка Ethernet/Wi‑Fi идёт через **NetworkManager хоста** (`nmcli`, D-Bus). На Pi overlay `compose.pi.yaml` подключает контейнер `player` к сетевому namespace хоста и монтирует `/var/run/dbus`, `/run/NetworkManager`, `/etc/NetworkManager`. Без этого файла (например Windows Docker) вкладка только для просмотра и показывает подсказку.

## Проверка после старта

```bash
docker compose ps
curl -s http://127.0.0.1:8081/api/health
curl -s http://127.0.0.1:8080/api/desk
```

## Обновление версии

```bash
git pull   # или распаковать новый архив в /opt/exib-player
docker compose -f compose.yaml -f compose.pi.yaml up -d --build
```

## Типичные проблемы на Pi

| Симптом | Что проверить |
|---------|----------------|
| mpv не стартует | `docker compose logs player`; файл `/data/run/mpv.log` в томе |
| Нет звука | проброс `/dev/snd`, кабель в нужный HDMI (vc4hdmi0/1 в коде плеера) |
| Чёрный экран | HDMI подключён до старта; `curl player:8765/api/health` внутри сети |
| Permission denied docker | пользователь в группе `docker`, новый сеанс SSH |

## Безопасность

- Пульт зала (`DESK_PORT`) открыт без логина — держите его в LAN выставки.
- Админка (`8081`) защищена сессией; не пробрасывайте порт в интернет без TLS/VPN.