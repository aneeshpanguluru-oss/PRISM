FROM alpine:3.20

RUN apk add --no-cache bind-tools coredns wget

COPY docker/dns/Corefile /etc/coredns/Corefile
COPY docker/dns/hosts /etc/coredns/hosts

ENTRYPOINT ["coredns"]
CMD ["-conf", "/etc/coredns/Corefile"]
