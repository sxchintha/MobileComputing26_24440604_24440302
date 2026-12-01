FROM alpine:3
RUN apk add --no-cache iproute2 iptables
COPY entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]
