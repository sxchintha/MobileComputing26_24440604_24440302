#!/bin/sh
# Make a CA, and certificates for the broker and the backend, in certs/. Clients trust the CA, so a server that
# is not ours is refused. Existing files are kept; delete certs/*.pem and certs/*.key to make new ones.
# A certificate names the addresses a client may connect to; add any other with EXTRA_SAN, such as IP:10.0.0.5.
set -eu
cd "$(dirname "$0")/certs"

if [ ! -e ca.pem ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=Bike-share test CA" \
        -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
        -keyout ca.key -out ca.pem
    rm -f server.pem backend.pem
fi

# make_cert <file name> <host name> <fixed address in docker-compose.yml>
make_cert() {
    [ ! -e "$1.pem" ] || { echo "keeping the existing $1.pem"; return; }
    openssl req -newkey rsa:2048 -nodes -subj "/CN=$2" -keyout "$1.key" -out "$1.csr"
    printf 'subjectAltName=DNS:%s,DNS:localhost,IP:127.0.0.1,IP:%s%s\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' \
        "$2" "$3" "${EXTRA_SAN:+,$EXTRA_SAN}" > "$1.ext"
    openssl x509 -req -in "$1.csr" -CA ca.pem -CAkey ca.key -CAcreateserial -days 365 -extfile "$1.ext" -out "$1.pem"
    rm "$1.csr" "$1.ext" ca.srl
    echo "made certs/$1.pem"
}

make_cert server mosquitto 172.31.0.11
make_cert backend backend 172.31.0.12
# The broker runs as another user inside its container.
chmod 644 server.key
