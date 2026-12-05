FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin app

COPY . .

RUN mkdir -p instance static/icons && chown app:app instance && chmod 750 instance \
    && chmod 755 /app/docker-entrypoint.sh

EXPOSE 5002

# Läuft als Benutzer "app" (siehe docker-entrypoint.sh)
ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:5002", "--workers", "1", "--threads", "4", "--timeout", "120", "app:app"]
