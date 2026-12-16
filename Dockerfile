# pinned by the multi-arch digest the API's and the worker's limits were measured on (1b-3b-2-4)
FROM python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535

WORKDIR /app

# SQL Server sources (5.8b): pyodbc needs Microsoft's ODBC Driver 18 (Microsoft's EULA, accepted
# here; ~20 MB). The rest of the app runs without it.
# Microsoft's own repo package carries the repo and its current signing keys.
RUN apt-get update -q && apt-get install -yq --no-install-recommends curl ca-certificates \
    && . /etc/os-release \
    && curl -fsSL -o /tmp/ms.deb "https://packages.microsoft.com/config/debian/${VERSION_ID}/packages-microsoft-prod.deb" \
    && dpkg -i /tmp/ms.deb && rm /tmp/ms.deb \
    && apt-get update -q && ACCEPT_EULA=Y apt-get install -yq --no-install-recommends msodbcsql18 unixodbc \
    && mkdir -p /etc/analystai \
    && curl -fsSL -o /etc/analystai/rds-global-bundle.pem https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem \
    && apt-get purge -yq curl && apt-get autoremove -yq && rm -rf /var/lib/apt/lists/*
# AWS RDS signs its MySQL/MariaDB/Postgres servers with its own CAs (MySQL/MariaDB
# ssl_mode=VERIFY_IDENTITY, Postgres sslmode=verify-full: both read this bundle)
ENV EXTRA_CA_BUNDLE=/etc/analystai/rds-global-bundle.pem

# Install uv (pinned for reproducibility)
RUN pip install uv==0.5.21

# Copy dependency manifests first — layer is cached unless they change
COPY pyproject.toml uv.lock ./
RUN uv sync --no-dev --frozen

# Copy application source (excluded by .dockerignore)
COPY . .

# Uploads directory must exist before the app starts
RUN mkdir -p uploads

EXPOSE 8000
CMD ["uv", "run", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
