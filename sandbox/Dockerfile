FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm git build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd --create-home --uid 10001 runner
COPY server.py /srv/server.py
USER runner
EXPOSE 8800
CMD ["python", "/srv/server.py"]
