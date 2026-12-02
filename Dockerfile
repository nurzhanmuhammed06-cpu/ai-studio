FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --create-home --uid 10001 studio
# Optional Claude Code CLI (uses the owner's own subscription login): docker compose build --build-arg INSTALL_CLAUDE=1
ARG INSTALL_CLAUDE=0
RUN if [ "$INSTALL_CLAUDE" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends nodejs npm git && \
      npm install -g @anthropic-ai/claude-code && rm -rf /var/lib/apt/lists/* /root/.npm; \
    fi
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Node (syntax checks of generated JavaScript) and headless Chromium (screenshots of results).
# Skip the browser on very small servers: docker compose build --build-arg INSTALL_BROWSER=0
ARG INSTALL_BROWSER=1
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends nodejs ffmpeg libatomic1 fonts-dejavu-core fonts-noto-color-emoji && rm -rf /var/lib/apt/lists/* && \
    if [ "$INSTALL_BROWSER" = "1" ]; then \
      pip install --no-cache-dir playwright==1.65.3 && playwright install --with-deps --only-shell chromium && \
      rm -rf /var/lib/apt/lists/*; \
    fi
COPY app ./app
COPY data ./data
COPY scripts ./scripts
RUN mkdir -p /srv/var && chown studio:studio /srv/var
USER studio
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import sqlite3; sqlite3.connect('/srv/var/studio.db').execute('select 1')" || exit 1
CMD ["python", "-m", "app.main"]
