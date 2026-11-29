# Cloud task gateway (FR-2/FR-4). Built by docker compose from this repo:
#   docker build -f deploy/gateway.Dockerfile -t qq-companion-gateway .
# Settings come from the environment (runtime/secrets/gateway.env); nothing secret is baked in.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY deploy/gateway-requirements.txt /app/requirements.txt
ARG PIP_INDEX=https://pypi.org/simple
RUN pip install --no-cache-dir --require-hashes -i "$PIP_INDEX" -r /app/requirements.txt
COPY gateway /app/gateway
COPY deploy/try_task.py /app/deploy/try_task.py

RUN useradd --uid 10001 --no-create-home gateway
USER gateway
EXPOSE 8787
CMD ["uvicorn", "gateway.app:app", "--host", "0.0.0.0", "--port", "8787", "--proxy-headers", "--no-server-header"]
