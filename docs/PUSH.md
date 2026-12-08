# Как залить в origin `exib-player`

Локальная копия с коммитом: `/root/exib-player` (ветка `main`, коммит `e32c4e8`).

На этом хосте `origin auth login` вернул HTTP 403 (нужна авторизация Cursor с рабочей станции).

```bash
export PATH="$HOME/.local/bin:$PATH"
origin auth login
origin repo create exib-player   # или: origin repo list — если репозиторий уже есть
cd /root/exib-player
git remote add origin <URL из origin repo create>
git push -u origin main
```

Если репозиторий **уже создан**, только:

```bash
git remote add origin https://origin.cursor.com/<namespace>/exib-player.git
git push -u origin main
```

Архив для переноса: в personal store `exib-player-snapshot.tar.gz` (см. README).