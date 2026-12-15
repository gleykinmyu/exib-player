FROM nginx:1.27-alpine

RUN apk add --no-cache gettext

COPY app/static/ /usr/share/nginx/html/
COPY docker/nginx/proxy_params /etc/nginx/proxy_params
COPY docker/nginx/admin.conf.template /etc/nginx/templates/admin.conf.template
COPY docker/nginx/desk.conf.template /etc/nginx/templates/desk.conf.template

RUN rm -f /etc/nginx/conf.d/default.conf

COPY docker/admin/docker-entrypoint.sh /docker-entrypoint.sh
RUN sed -i 's/\r$//' /docker-entrypoint.sh && chmod +x /docker-entrypoint.sh

ENV PLAYER_UPSTREAM=player:8765 \
    DESK_PORT=8080 \
    MEDIA_DIR=/data/media \
    STATIC_ROOT=/usr/share/nginx/html

EXPOSE 8081

ENTRYPOINT ["/docker-entrypoint.sh"]