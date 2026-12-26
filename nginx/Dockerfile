FROM nginx:1.31.3

ENV TZ=Asia/Shanghai
RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone
RUN echo 'export LANG="C.UTF-8"' >> /etc/profile

USER root
WORKDIR /root

ARG APT_MIRROR=mirrors.aliyun.com
RUN set -eux; \
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources; do \
        [ -f "$f" ] || continue; \
        sed -i \
            -e "s|deb.debian.org|${APT_MIRROR}|g" \
            -e "s|security.debian.org|${APT_MIRROR}|g" \
            "$f"; \
    done; \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        tzdata \
        curl \
        openssl \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# RUN curl https://get.acme.sh | sh --install --force
# RUN /root/.acme.sh/acme.sh --set-default-ca --server letsencrypt

COPY ./acme.sh-3.0.7.tar.gz /tmp/acme.sh.tar.gz

ARG ACME_EMAIL=admin@example.com
RUN mkdir -p /opt/acme \
    && tar -xzf /tmp/acme.sh.tar.gz -C /tmp \
        --no-same-permissions --no-same-owner \
    && cd /tmp/acme.sh-* \
    && ./acme.sh --install \
        --home /root/.acme.sh \
        --accountemail "${ACME_EMAIL}" \
        --nocron \
        --force \
    && cd / \
    && /root/.acme.sh/acme.sh --set-default-ca --server letsencrypt \
    && /root/.acme.sh/acme.sh --version \
    && rm -rf /tmp/acme.sh-* /tmp/acme.sh.tar.gz

COPY root/  /root/
RUN chmod +x /root/entrypoint.sh

ENTRYPOINT ["/root/entrypoint.sh"]
