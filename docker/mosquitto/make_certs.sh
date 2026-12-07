#!/bin/sh
# Make a CA and a broker certificate in certs/. Clients trust the CA, so a broker that is not ours is refused.
# The certificate names the addresses a client may connect to; add any other with EXTRA_SAN, such as IP:10.0.0.5.
set -eu
cd "$(dirname "$0")/certs"
[ ! -e ca.pem ] || { echo "keeping the existing certificates; delete certs/*.pem and certs/*.key to make new ones"; exit 0; }

openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=Bike-share test CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -keyout ca.key -out ca.pem
openssl req -newkey rsa:2048 -nodes -subj "/CN=mosquitto" -keyout server.key -out server.csr
printf 'subjectAltName=DNS:mosquitto,DNS:localhost,IP:127.0.0.1,IP:172.31.0.11%s\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' "${EXTRA_SAN:+,$EXTRA_SAN}" > server.ext
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 365 -extfile server.ext -out server.pem
rm server.csr server.ext ca.srl
# The broker runs as another user inside its container.
chmod 644 server.key
echo "made certs/ca.pem and certs/server.pem"
