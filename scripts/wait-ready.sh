#!/bin/sh
# **************************************************************************** #
#                                                                              #
#                                                         :::      ::::::::    #
#    wait-ready.sh                                     :+:      :+:    :+:    #
#                                                     +:+ +:+         +:+      #
#    By: rbaticle <rbaticle@student.42.fr>          +#+  +:+       +#+         #
#                                                 +#+#+#+#+#+   +#+            #
#    Created: 2026/11/30 by rbaticle                #+#    #+#             #
#    Updated: 2026/11/30 by rbaticle               ###   ########.fr        #
#                                                                              #
# **************************************************************************** #

# Attend que la stack soit réellement prête à répondre, puis rend la main.
#
# `docker compose up -d` rend la main dès que les conteneurs sont démarrés, pas
# prêts : nginx doit générer son certificat TLS, le backend doit jouer ses
# migrations. Lancé tout de suite après, un curl reçoit 000 (connexion refusée)
# ou 502 (upstream pas encore prêt). D'où ce script, appelé entre `up` et les tests.
#
# Sortie : 0 si prêt, 1 si délai dépassé.

set -u

HTTPS_BASE="${1:-https://127.0.0.1:4443}"
HTTP_BASE="${2:-http://127.0.0.1:8080}"
TIMEOUT="${3:-60}"

# Attend deux signaux distincts :
#   - /healthz : nginx lui-même (réponse statique, ne dépend d'aucun upstream) ;
#   - /        : nginx ET le frontend (passe par un proxy_pass) -> prouve les upstreams.
ready() {
	h=$(curl -sk -o /dev/null -w '%{http_code}' "$HTTPS_BASE/healthz" 2>/dev/null)
	r=$(curl -sk -o /dev/null -w '%{http_code}' "$HTTPS_BASE/" 2>/dev/null)
	p=$(curl -s -o /dev/null -w '%{http_code}' "$HTTP_BASE/some-page" 2>/dev/null)
	[ "$h" = "200" ] && [ "$r" = "200" ] && [ "$p" = "301" ]
}

elapsed=0
until ready; do
	if [ "$elapsed" -ge "$TIMEOUT" ]; then
		echo "ATTENTE : stack non prête après ${TIMEOUT}s (healthz=$h /=$r http=$p)" >&2
		echo "  docker compose logs nginx backend frontend" >&2
		exit 1
	fi
	sleep 1
	elapsed=$((elapsed + 1))
done

echo "stack prête (${elapsed}s)"
