FROM alpine:3.20
RUN apk add --no-cache keepalived
COPY check_lb.sh notify.sh /usr/local/bin/
RUN chmod 755 /usr/local/bin/check_lb.sh /usr/local/bin/notify.sh
ENTRYPOINT ["keepalived", "--dont-fork", "--log-console", "--log-detail", "--use-file=/etc/keepalived/keepalived.conf"]
