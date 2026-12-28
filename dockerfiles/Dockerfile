FROM python:3.12-bookworm
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ARG CUPCAKE_VERSION=""
ENV CUPCAKE_VERSION=${CUPCAKE_VERSION}

# Install PostgreSQL client (same as main CUPCAKE)
RUN curl https://www.postgresql.org/media/keys/ACCC4CF8.asc | gpg --dearmor | tee /etc/apt/trusted.gpg.d/apt.postgresql.org.gpg > /dev/null
RUN sh -c 'echo "deb http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list'
RUN apt-key adv --keyserver keyserver.ubuntu.com --recv-keys 7FCC7D46ACCC4CF8
RUN apt-get update
RUN apt-get -y install postgresql-client-15

# Multi-architecture Supercronic installation (same as main CUPCAKE)
ARG TARGETARCH
ENV SUPERCRONIC_VERSION=v0.2.33

# Set architecture-specific variables
RUN if [ -z "${TARGETARCH}" ]; then export TARGETARCH="amd64"; fi && \
    case "${TARGETARCH}" in \
    "amd64") \
        export SUPERCRONIC_ARCH="linux-amd64" && \
        export SUPERCRONIC_SHA1SUM="71b0d58cc53f6bd72cf2f293e09e294b79c666d8" ;; \
    "arm64") \
        export SUPERCRONIC_ARCH="linux-arm64" && \
        export SUPERCRONIC_SHA1SUM="e0f0c06ebc5627e43b25475711e694450489ab00" ;; \
    *) \
        echo "Unsupported architecture: ${TARGETARCH}" && exit 1 ;; \
    esac && \
    export SUPERCRONIC_URL="https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-${SUPERCRONIC_ARCH}" && \
    export SUPERCRONIC="supercronic-${SUPERCRONIC_ARCH}" && \
    curl -fsSLO "$SUPERCRONIC_URL" && \
    echo "${SUPERCRONIC_SHA1SUM}  ${SUPERCRONIC}" | sha1sum -c - && \
    chmod +x "$SUPERCRONIC" && \
    mv "$SUPERCRONIC" "/usr/local/bin/supercronic"

WORKDIR /app
RUN addgroup --system cupcake && adduser --system --ingroup cupcake cupcake && \
    mkdir -p /app/media /app/media/temp /app/staticfiles

# Install Poetry
RUN pip install --upgrade pip && pip install poetry
RUN poetry config virtualenvs.create false

# Copy application code
COPY . /app/

# Install dependencies from committed lockfile
RUN poetry install --only=main --no-interaction --no-ansi

# Collect static files and drop root privileges
RUN python manage.py collectstatic --noinput && \
    chown -R cupcake:cupcake /app/media /app/staticfiles

USER cupcake

EXPOSE 8000
CMD ["gunicorn","--workers=4", "cupcake_vanilla.asgi:application", "--bind", "0.0.0.0:8000","--timeout", "300", "-k", "uvicorn.workers.UvicornWorker", "--log-level", "info"]
