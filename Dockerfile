# Exact versions (checked on Docker Hub 3 Dec 2026). Bump deliberately, then rerun the tests.
FROM python:3.12.16-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Exact, hash-checked dependency versions: a rebuild next year installs the same code.
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY alembic.ini .
COPY app ./app

# Run as an unprivileged user
RUN useradd --create-home --uid 10001 bot
USER bot

# Migrations run in the separate one-shot `migrate` service (as the schema owner);
# the bot itself only ever holds the restricted nisye_app credentials.
CMD ["python", "-m", "app.main"]
