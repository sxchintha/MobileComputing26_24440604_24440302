FROM alpine:3
# tcpdump records the locks' traffic for the byte and radio-on measurements.
RUN apk add --no-cache iproute2 iptables tcpdump
COPY entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/bin/sh", "/entrypoint.sh"]
