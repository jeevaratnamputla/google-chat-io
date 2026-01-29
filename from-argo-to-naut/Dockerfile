# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Create non-root user
RUN adduser --disabled-password --gecos "" appuser

WORKDIR /app

# Install deps
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copy app
COPY post_to_gc_argonaut.py .

# Drop privileges
USER appuser

EXPOSE 7070
# Use gunicorn to serve Flask app "service:app"
CMD ["gunicorn", "--bind", "0.0.0.0:7070", "--workers", "2", "--threads", "4", "service:app"]
