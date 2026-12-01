FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
RUN useradd --create-home --uid 10001 studio
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY data ./data
RUN mkdir -p /srv/var && chown studio:studio /srv/var
USER studio
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -c "import sqlite3; sqlite3.connect('/srv/var/studio.db').execute('select 1')" || exit 1
CMD ["python", "-m", "app.main"]
