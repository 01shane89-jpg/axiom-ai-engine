#!/bin/bash
# Runs once inside the sealed browser machine (see sealed_vm.py), as root, over the app's own
# encrypted link. The machine's only way out is the app's web proxy at 127.0.0.1:3128.
set -euo pipefail
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export DEBIAN_FRONTEND=noninteractive
echo "step: packages"
cat > /etc/apt/apt.conf.d/90sealed <<'APT'
Acquire::http::Proxy "http://127.0.0.1:3128";
Acquire::https::Proxy "http://127.0.0.1:3128";
Acquire::Retries "3";
APT
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service 2>/dev/null || true
apt-get -q update
apt-get -q -y -o Dpkg::Options::=--force-confold full-upgrade
apt-get -q -y install --no-install-recommends chromium chromium-sandbox fonts-noto-core fonts-noto-cjk \
  lightdm nftables openbox x11-xserver-utils xserver-xorg-core xserver-xorg-input-libinput dbus-x11

echo "step: browser"
id web >/dev/null 2>&1 || useradd --create-home --shell /bin/bash web
passwd --lock web >/dev/null
install -d /etc/chromium/policies/managed
cat > /etc/chromium/policies/managed/sealed.json <<'JSON'
{
  "ProxySettings": {"ProxyMode": "fixed_servers", "ProxyServer": "http://127.0.0.1:3128", "ProxyBypassList": "<-loopback>"},
  "DnsOverHttpsMode": "off",
  "WebRtcIPHandling": "disable_non_proxied_udp",
  "QuicAllowed": false,
  "DownloadRestrictions": 3,
  "URLBlocklist": ["file://*", "ftp://*", "view-source:file://*"],
  "ExtensionInstallBlocklist": ["*"],
  "PasswordManagerEnabled": false,
  "AutofillAddressEnabled": false,
  "AutofillCreditCardEnabled": false,
  "BrowserSignin": 0,
  "SyncDisabled": true,
  "MetricsReportingEnabled": false,
  "DefaultNotificationsSetting": 2,
  "DefaultGeolocationSetting": 2,
  "DefaultWebUsbGuardSetting": 2,
  "DefaultSerialGuardSetting": 2,
  "VideoCaptureAllowed": false,
  "AudioCaptureAllowed": false,
  "PrintingEnabled": false,
  "HomepageLocation": "about:blank",
  "NewTabPageLocation": "about:blank",
  "BackgroundModeEnabled": false
}
JSON
install -d -o web -g web /home/web/.config /home/web/.config/openbox
cat > /home/web/.config/openbox/autostart <<'SH'
xset s off -dpms
xrandr --size 1280x800 2>/dev/null || true
(while true; do
  chromium --user-data-dir=/home/web/browser --no-first-run --no-default-browser-check --start-maximized \
    --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --force-renderer-accessibility about:blank
  sleep 1
done) &
SH
chown -R web:web /home/web/.config
cat > /usr/local/bin/sealed-open <<'SH'
#!/bin/bash
# Opens one web address (read from the app) as a new tab in the browser that is running.
IFS= read -r url
[[ "$url" =~ ^https?://[[:graph:]]+$ ]] || exit 2
for _ in $(seq 60); do
  curl -sf --noproxy '*' -o /dev/null http://127.0.0.1:9222/json/version && break
  sleep 1
done
exec timeout 20 chromium --user-data-dir=/home/web/browser "$url" >/dev/null 2>&1
SH
chmod 755 /usr/local/bin/sealed-open
install -d /etc/lightdm/lightdm.conf.d
cat > /etc/lightdm/lightdm.conf.d/50-sealed.conf <<'CONF'
[Seat:*]
autologin-user=web
autologin-user-timeout=0
user-session=openbox
CONF
systemctl set-default graphical.target
systemctl enable lightdm

echo "step: network"
# Nothing leaves this machine by itself; only the app's own link comes in.
cat > /etc/nftables.conf <<'NFT'
#!/usr/sbin/nft -f
flush ruleset
table inet sealed {
  chain input {
    type filter hook input priority 0; policy drop;
    iif lo accept
    ct state established,related accept
    tcp dport 22 accept
  }
  chain forward { type filter hook forward priority 0; policy drop; }
  chain output {
    type filter hook output priority 0; policy drop;
    oif lo accept
    ct state established,related accept
  }
}
NFT
cat > /etc/sysctl.d/90-sealed.conf <<'CTL'
net.ipv6.conf.all.disable_ipv6 = 1
net.ipv6.conf.default.disable_ipv6 = 1
CTL
sysctl -q --system >/dev/null
nft -c -f /etc/nftables.conf
systemctl enable nftables  # from the next start on: switched on now, it would cut this very link
cat > /etc/ssh/sshd_config.d/10-sealed.conf <<'SSHD'
AllowUsers keeper
PasswordAuthentication no
PermitRootLogin no
X11Forwarding no
AllowAgentForwarding no
SSHD
systemctl reload ssh

echo "step: tidy"
apt-get -q clean
truncate -s 0 /var/log/*.log 2>/dev/null || true
sync
echo "step: done"
