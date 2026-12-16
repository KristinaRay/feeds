FROM python:3.12-slim

ARG VERSION_TAG=unknown
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    VERSION_TAG=${VERSION_TAG}

COPY pyproject.toml requirements.txt README.md ./
COPY backend ./backend
COPY frontend ./frontend

RUN pip install --no-cache-dir -e .

EXPOSE 8000 8501
