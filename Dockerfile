# The API, and nothing else: the database is a separate container (see docker-compose.yml).
#
#   docker build -t labtrack-api .
#   docker run --rm -p 8000:8000 -e LABTRACK_DSN=... -e LABTRACK_API_KEYS=name:write:a-key-of-16-or-more-characters labtrack-api
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# psycopg[binary] brings its own libpq, so the slim image needs no system packages.
RUN pip install .

# The server does not need to be root.
RUN useradd --system --no-create-home --shell /usr/sbin/nologin api
USER api

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=2)"]

# 0.0.0.0 inside the container; the port is published (or not) by whoever runs it.
CMD ["python", "-m", "labtrack_api", "--host", "0.0.0.0", "--port", "8000"]
