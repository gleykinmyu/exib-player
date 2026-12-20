# Восстановление видеоплеера на Raspberry Pi

Для новой установки используйте [инструкцию Docker](DOCKER-DEPLOY.md) и текущую конфигурацию Compose. В Git есть исходники, Dockerfile, три сервиса и оба демонстрационных ролика. Рабочие пароли, токены, настройки площадки и состояние тома хранятся отдельно.

## Проверка до запуска

На выделенной Pi с Docker Compose v2 из корня свежего клона выполните

```sh
set -eu
test -s app/media/alpha.mp4
test -s app/media/testsrc.mp4
test -e .env || (umask 077 && cp .env.example .env)
docker compose -p exib-player-main -f compose.yaml -f compose.pi.yaml config --services
```

Должны присутствовать `player`, `host`, `admin`. Задайте новые секреты в локальном окружении. Проверьте порты, доступ к D-Bus и устройствам, а также подключённые каталоги. Сервис host может менять сеть компьютера. Для проверки используйте отдельное устройство с локальной консолью.

```sh
docker compose -p exib-player-main -f compose.yaml -f compose.pi.yaml up -d --build
docker compose -p exib-player-main -f compose.yaml -f compose.pi.yaml ps
```

Проверьте вход в панель, проигрывание и остановку обоих роликов на HDMI, сохранение настроек после перезапуска. При пустом томе создаются начальные данные. Для возврата конкретных настроек нужен закрытый архив тома до первого запуска.

## Сверка с испытанной сборкой

[Архивный патч](legacy-pi.patch) не применяется при обычной сборке. Он возвращает вызовы rfkill без проверки устройства и открывает весь /dev привилегированному сервису. Используйте его только для воспроизведения прежнего состояния в изолированной среде.

Из корня актуального клона в Bash можно сверить файлы без запуска контейнеров

```bash
set -eu
base=ade95d882a037be4f26fbcad3573914573a847be
work=$(mktemp -d)
git archive "$base" | tar -x -C "$work"
(
  cd "$work"
  git apply --check -
) < docs/legacy-pi.patch
(cd "$work" && git apply -) < docs/legacy-pi.patch
(cd "$work" && sha256sum -c - <<'SUMS'
197da5414458f00ef5206be9d4ea58168a9e0876701bcba84788d5022399ed3f  app/net.py
48bce630ef53e48af60e8b03d6ffb16d6b2ba5e64e39b27107eb5428e30d8bf5  compose.pi.yaml
SUMS
)
echo "$work"
```

Сверка подтверждает совпадение двух файлов. Для побайтового восстановления образов используйте сохранённый экспорт Docker. Повторная сборка может получить другие версии зависимостей.
