# KARA's Linux desktop with a browser, shown in the web app («Машины») through Guacamole (VNC).
# No secrets in the image: the VNC password comes from the environment at start (DESKTOP_VNC_PASSWORD).
FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive LANG=ru_RU.UTF-8 LC_ALL=ru_RU.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
      xfce4 xfce4-terminal thunar mousepad dbus-x11 xauth x11-xserver-utils \
      tigervnc-standalone-server tigervnc-tools \
      chromium fonts-dejavu fonts-noto-color-emoji fonts-liberation2 locales ca-certificates curl \
    && sed -i 's/# ru_RU.UTF-8/ru_RU.UTF-8/; s/# en_US.UTF-8/en_US.UTF-8/' /etc/locale.gen && locale-gen \
    && apt-get purge -y xfce4-power-manager xscreensaver light-locker 2>/dev/null; apt-get autoremove -y; \
    rm -rf /var/lib/apt/lists/* \
    && echo 'export CHROMIUM_FLAGS="$CHROMIUM_FLAGS --no-sandbox --disable-dev-shm-usage --password-store=basic"' > /etc/chromium.d/kara \
    && useradd -m -u 1000 -s /bin/bash kara
COPY start.sh /usr/local/bin/kara-desktop
RUN chmod 0755 /usr/local/bin/kara-desktop
USER kara
WORKDIR /home/kara
EXPOSE 5901
CMD ["kara-desktop"]
