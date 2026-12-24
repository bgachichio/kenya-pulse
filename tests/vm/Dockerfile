# Debian 12 as the VM runs it, systemd as process 1. Test only: never deployed.
FROM debian@sha256:b67460dbc208490b4a9bc304fbf64bdbba683ac535343686e2fe5639eeffd9e6
RUN apt-get update -qq && apt-get install -y -qq systemd systemd-sysv cron curl python3 python3-requests python3-bs4 python3-lxml python3-venv acl procps >/dev/null && systemctl mask systemd-networkd-wait-online.service systemd-resolved.service
CMD ["/sbin/init"]
