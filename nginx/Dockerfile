ARG CRS_TAG=nginx
FROM docker.io/owasp/modsecurity-crs:${CRS_TAG}

USER root
COPY --chown=nginx:nginx templates/ /etc/nginx/templates/
COPY --chown=nginx:nginx rules/ /etc/modsecurity.d/owasp-crs/rules/
# Certificat SAN + EKU (requis par Safari/WebKit) : doit passer avant le
# 10-generate-certificate.sh de l'image, qui ne fait rien si la cle existe.
COPY --chown=nginx:nginx scripts/05-generate-san-certificate.sh /docker-entrypoint.d/05-generate-san-certificate.sh
RUN chmod +x /docker-entrypoint.d/05-generate-san-certificate.sh
USER nginx
