FROM python:3.13-slim
# The same tools as the studio image (Chromium, ffmpeg, Node, fonts), so the self-improvement exam runs every
# test here, without secrets: a test skipped or failing "for lack of a browser" hides real breaks (04.12 /video).
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm git build-essential curl ca-certificates \
      ffmpeg libatomic1 fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji \
    && pip install --no-cache-dir playwright==1.65.3 && playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright && rm -rf /var/lib/apt/lists/* && useradd --create-home --uid 10001 runner \
    && mkdir -p /opt/pw-browsers \
    && ln -s "$(find /ms-playwright -path '*/chrome-linux*/chrome' -type f | head -1)" /opt/pw-browsers/chromium \
    && /opt/pw-browsers/chromium --version
# the tests look for the browser at /opt/pw-browsers/chromium (where the developers' machines have it)
ENV CHROMIUM_PATH=/opt/pw-browsers/chromium
COPY server.py /srv/server.py
USER runner
EXPOSE 8800
CMD ["python", "/srv/server.py"]
