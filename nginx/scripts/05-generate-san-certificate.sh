#!/bin/sh
# Certificat TLS auto-signe conforme aux exigences Apple (macOS 10.15 / iOS 13+)
# et aux navigateurs modernes :
#   - subjectAltName : Safari/WebKit ne fait plus confiance au CommonName seul
#     et REFUSE la connexion (sans bouton "continuer") si le SAN est absent ;
#   - extendedKeyUsage = serverAuth : requis par Apple pour tout certificat
#     emis apres juillet 2019 ;
#   - validite <= 825 jours : limite Apple (365 jours ici).
# Genere avant le script de l'image CRS (10-generate-certificate.sh), qui
# ne fait rien si server.key existe deja.
set -eu

PREFIX="/etc/nginx/conf"
KEY_FILE="${PREFIX}/server.key"
CERT_FILE="${PREFIX}/server.crt"

if [ -f "${KEY_FILE}" ]; then
    exit 0
fi

echo "${0}: generating Safari-compliant certificate (SAN + EKU)"

openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
    -sha256 -days 365 \
    -keyout "${KEY_FILE}" -out "${CERT_FILE}" \
    -subj "/CN=localhost/emailAddress=none@none.com/C=US/ST=NY/L=NY/O=MyOrg/OU=MyUnit" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1,IP:::1" \
    -addext "extendedKeyUsage=serverAuth" \
    -addext "basicConstraints=critical,CA:FALSE"

chmod 600 "${KEY_FILE}" "${CERT_FILE}"

echo "${0}: generated ${KEY_FILE} and ${CERT_FILE}"
