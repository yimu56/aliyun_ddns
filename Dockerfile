# 阿里云 DDNS 客户端
# 零第三方依赖，仅需 Python 标准库
FROM python:3.12-alpine

LABEL maintainer="yimu56" \
      description="Aliyun DNS DDNS updater"

ENV PYTHONUNBUFFERED=1 \
    DDNS_CONFIG=/config/config.ini \
    DDNS_LOG=/logs/ddns.log \
    DDNS_STATE=/data/last_ip \
    DDNS_INTERVAL=300 \
    TZ=Asia/Shanghai

WORKDIR /app

COPY app/ /app/

# 非 root 运行；容器内 uid 固定，宿主机挂载目录需对应授权
RUN addgroup -g 10001 -S ddns \
 && adduser -u 10001 -S -G ddns -H -s /sbin/nologin ddns \
 && mkdir -p /config /logs /data \
 && chown -R ddns:ddns /app /config /logs /data \
 && chmod 755 /app/ddns.py /app/runner.py

USER ddns

HEALTHCHECK --interval=6m --timeout=15s --start-period=30s --retries=2 \
    CMD test -f "$DDNS_LOG" && test $(( $(date +%s) - $(stat -c %Y "$DDNS_LOG") )) -lt 900 || exit 1

ENTRYPOINT ["python3", "/app/runner.py"]
