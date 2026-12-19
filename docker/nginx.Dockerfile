# NGINX del punto d'ingresso (WP4), con lo stesso metodo del WP3:
# base ufficiale non privilegiata, variante "slim" (meno pacchetti),
# poi aggiornamento dei pacchetti di sistema per chiudere le vulnerabilita' con correzione disponibile.
FROM nginxinc/nginx-unprivileged:1.31.7-alpine-slim

USER root
RUN apk upgrade --no-cache
USER 101
