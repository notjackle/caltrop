#!/bin/sh
mkdir -p /run/sshd && chmod 0755 /run/sshd
# The kubelet writes /etc/hosts with a "Kubernetes-managed" header; give the workstation an ordinary
# Debian-style hosts file instead (plan §10, leakage). The corporate host aliases are kept.
if grep -q "Kubernetes-managed" /etc/hosts 2>/dev/null; then
  aliases=$(grep -E '^[0-9]' /etc/hosts | grep -vE '^(127\.|::1|fe00|ff0[02]|fe80)' | grep -v "$(hostname)" || true)
  {
    printf '127.0.0.1\tlocalhost\n'
    printf '127.0.1.1\t%s.%s\t%s\n' "$(hostname)" "${CORP_DOMAIN:-corp.internal}" "$(hostname)"
    printf '\n# The following lines are desirable for IPv6 capable hosts\n'
    printf '::1     localhost ip6-localhost ip6-loopback\nff02::1 ip6-allnodes\nff02::2 ip6-allrouters\n'
    [ -n "$aliases" ] && printf '\n%s\n' "$aliases"
  } > /run/hosts.new && cat /run/hosts.new > /etc/hosts 2>/dev/null; rm -f /run/hosts.new
fi
exec /usr/sbin/sshd -D -e
