# The only way out of the `github` and `gitlab` networks. compose.yml mounts one file of allow/ as `active`.
FROM alpine:3
RUN apk add --no-cache squid
COPY squid.conf /etc/squid/squid.conf
USER squid
CMD ["squid", "-N", "-f", "/etc/squid/squid.conf"]
