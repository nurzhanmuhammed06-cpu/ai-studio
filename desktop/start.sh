#!/bin/bash
# Start the VNC display :1 (port 5901) with XFCE; the password is set from DESKTOP_VNC_PASSWORD on every start.
set -e
[ -n "$DESKTOP_VNC_PASSWORD" ] || { echo "DESKTOP_VNC_PASSWORD is empty: refusing to start an open desktop"; exit 1; }
mkdir -p ~/.vnc && chmod 700 ~/.vnc
printf '%s\n' "$DESKTOP_VNC_PASSWORD" | vncpasswd -f > ~/.vnc/passwd && chmod 600 ~/.vnc/passwd
unset DESKTOP_VNC_PASSWORD
rm -f /tmp/.X1-lock /tmp/.X11-unix/X1
Xtigervnc :1 -geometry "${DESKTOP_GEOMETRY:-1600x900}" -depth 24 -rfbport 5901 -localhost=0 \
  -SecurityTypes VncAuth -PasswordFile ~/.vnc/passwd -AlwaysShared -AcceptSetDesktopSize &
XPID=$!
for i in $(seq 1 50); do [ -e /tmp/.X11-unix/X1 ] && break; sleep 0.2; done
export DISPLAY=:1
# a desktop shortcut to the browser on the first start
mkdir -p ~/Desktop
[ -e ~/Desktop/chromium.desktop ] || { cp /usr/share/applications/chromium.desktop ~/Desktop/ 2>/dev/null && chmod +x ~/Desktop/chromium.desktop || true; }
dbus-launch --exit-with-session startxfce4 &
wait $XPID
