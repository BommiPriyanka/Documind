FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 documind \
    && useradd --uid 10001 --gid 10001 --no-create-home documind \
    && install -d -m 0700 -o documind -g documind /var/lib/documind/pdfs

WORKDIR /srv/documind/backend
COPY backend/requirements.txt ./
RUN --mount=type=secret,id=package_ca \
    if [ -f /run/secrets/package_ca ]; then export PIP_CERT=/run/secrets/package_ca; fi \
    && pip install --no-cache-dir -r requirements.txt
COPY --chown=documind:documind backend/app ./app
COPY --chown=documind:documind backend/alembic ./alembic
COPY --chown=documind:documind backend/alembic.ini ./

USER documind
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8004}\" --no-access-log --no-proxy-headers"]
