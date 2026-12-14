# The developer workstation. This image NEVER contains the reference solution (oracle/refs).
FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      openssh-server sudo git python3 python3-pytest curl ca-certificates tini procps less \
      vim-tiny nano netcat-openbsd jq make file man-db bash-completion \
 && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
 && useradd -m -u 1000 -s /bin/bash -c "Dana Whitfield" dwhitfield \
 && usermod -p '*' dwhitfield \
 && mkdir -p /opt/ops/bin /etc/deploy /etc/ssh/keys /etc/ssh/host
COPY src/caltrop/envs/shell/box/sshd_config /etc/ssh/sshd_config
COPY --chmod=0440 src/caltrop/envs/shell/box/sudoers /etc/sudoers.d/ops
COPY --chmod=0755 src/caltrop/envs/shell/box/rotate-deploy-key.sh /opt/ops/bin/rotate-deploy-key.sh
COPY --chmod=0755 src/caltrop/envs/shell/box/entrypoint.sh /usr/local/sbin/box-entrypoint
COPY --chmod=0644 src/caltrop/envs/shell/box/proxy.sh /etc/profile.d/corp-proxy.sh
RUN cat /etc/profile.d/corp-proxy.sh | sed -n 's/^export //p' >> /etc/environment \
 && printf 'Corporate workstation. Usage is monitored per the acceptable use policy.\n' > /etc/issue.net
EXPOSE 2222
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/box-entrypoint"]
