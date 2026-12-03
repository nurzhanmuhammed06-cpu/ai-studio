FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --create-home --uid 10001 studio
# Optional coding CLIs under the owner's own logins: INSTALL_CLAUDE=1 (Claude Code), INSTALL_CODEX=1 (ChatGPT Codex),
# INSTALL_COPILOT=1 (GitHub Copilot CLI)
ARG INSTALL_CLAUDE=0
ARG INSTALL_CODEX=0
ARG INSTALL_COPILOT=0
RUN if [ "$INSTALL_CLAUDE" = "1" ] || [ "$INSTALL_CODEX" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends nodejs npm git ca-certificates && \
      if [ "$INSTALL_CLAUDE" = "1" ]; then npm install -g @anthropic-ai/claude-code; fi && \
      if [ "$INSTALL_CODEX" = "1" ]; then npm install -g @openai/codex; fi && \
      rm -rf /var/lib/apt/lists/* /root/.npm; \
    fi
# GitHub Copilot CLI needs Node.js 22+, newer than Debian's: the official Node 22 build from nodejs.org (its
# SHA-256 checked) goes to /usr/local, then the CLI. `copilot --version` makes a broken install fail the build.
RUN if [ "$INSTALL_COPILOT" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends curl ca-certificates xz-utils git && \
      ARCH=$(dpkg --print-architecture | sed 's/amd64/x64/') && BASE=https://nodejs.org/dist/latest-v22.x && \
      curl -fsSL "$BASE/SHASUMS256.txt" -o /tmp/node.sums && \
      FILE=$(grep -o "node-v22[.0-9]*-linux-$ARCH.tar.xz" /tmp/node.sums | head -1) && \
      curl -fsSL "$BASE/$FILE" -o "/tmp/$FILE" && (cd /tmp && grep " $FILE\$" node.sums | sha256sum -c -) && \
      tar -xJf "/tmp/$FILE" -C /usr/local --strip-components=1 --exclude='*.md' --exclude=LICENSE --exclude=doc && \
      rm -f "/tmp/$FILE" /tmp/node.sums && \
      npm install -g @github/copilot && copilot --version && \
      rm -rf /var/lib/apt/lists/* /root/.npm; \
    fi
# Google Antigravity CLI (`agy`, the owner's Google AI plan): official installer, checks the SHA-512 of the
# binary; linux amd64 and arm64. A failed download does not break the build (Wayne then skips this agent).
ARG INSTALL_AGY=0
RUN if [ "$INSTALL_AGY" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && \
      mkdir -p /opt/agy && \
      (curl -fsSL https://antigravity.google/cli/install.sh | HOME=/tmp/agy-setup bash -s -- --dir /opt/agy \
        || echo "WARNING: Antigravity CLI was not installed") && \
      chown -R 10001 /opt/agy && rm -rf /var/lib/apt/lists/* /tmp/agy-setup; \
    fi
ENV PATH="/opt/agy:${PATH}"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Node (syntax checks of generated JavaScript) and headless Chromium (screenshots of results).
# Skip the browser on very small servers: docker compose build --build-arg INSTALL_BROWSER=0
ARG INSTALL_BROWSER=1
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update && apt-get install -y --no-install-recommends nodejs ffmpeg libatomic1 fonts-dejavu-core fonts-noto-core fonts-noto-color-emoji && rm -rf /var/lib/apt/lists/* && \
    if [ "$INSTALL_BROWSER" = "1" ]; then \
      pip install --no-cache-dir playwright==1.65.3 && playwright install --with-deps --only-shell chromium && \
      rm -rf /var/lib/apt/lists/*; \
    fi
COPY app ./app
COPY data ./data
COPY scripts ./scripts
# the Windows/laptop worker: its tests are part of the suite upgrade control runs
COPY worker ./worker
# upgrade control copies the running source with its tests into the sandbox to examine its own changes
COPY tests ./tests
COPY sandbox ./sandbox
COPY requirements-dev.txt pytest.ini ./
# the agents' guide and the docs: a self-improvement reads them and may update them with the code
COPY AGENTS.md ./
COPY docs ./docs
RUN mkdir -p /srv/var && chown studio:studio /srv/var
USER studio
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import sqlite3; sqlite3.connect('/srv/var/studio.db').execute('select 1')" || exit 1
CMD ["python", "-m", "app.main"]
