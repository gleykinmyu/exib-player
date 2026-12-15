.PHONY: help up up-pi up-bind down logs ps build install-docker

COMPOSE := $(shell if docker compose version >/dev/null 2>&1; then echo "docker compose"; elif command -v docker-compose >/dev/null 2>&1; then echo "docker-compose"; else echo "docker compose"; fi)
FILES_BASE := -f compose.yaml
FILES_PI := $(FILES_BASE) -f compose.pi.yaml
FILES_BIND := $(FILES_BASE) -f compose.bind.yaml
FILES_PI_BIND := $(FILES_PI) -f compose.bind.yaml

help:
	@echo "Цели:"
	@echo "  make up        — браузерный режим (без HDMI)"
	@echo "  make up-pi     — Raspberry Pi / Linux + mpv (DRM)"
	@echo "  make up-bind   — named volume + каталог ./data на хосте"
	@echo "  make down      — остановить контейнеры"
	@echo "  make logs      — логи player + admin"
	@echo "  make ps        — статус"
	@echo "  make build     — пересборка образов (up-pi)"
	@echo "  make install-docker — установить Docker (sudo)"

up:
	$(COMPOSE) $(FILES_BASE) up -d --build

up-pi:
	$(COMPOSE) $(FILES_PI) up -d --build

up-bind:
	$(COMPOSE) $(FILES_PI_BIND) up -d --build
	mkdir -p data/media data/persist/exib data/run

down:
	-$(COMPOSE) $(FILES_PI) down
	-$(COMPOSE) $(FILES_BASE) down

logs:
	$(COMPOSE) $(FILES_BASE) logs -f --tail=200 player admin

ps:
	$(COMPOSE) $(FILES_BASE) ps

build:
	$(COMPOSE) $(FILES_PI) build --no-cache

install-docker:
	sudo ./sbin/exib-docker-install