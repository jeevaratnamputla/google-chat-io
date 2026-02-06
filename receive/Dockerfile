# receive/Dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY receive_chat_messages.py ./

# Create a non-root user for security
RUN groupadd -r appuser && useradd -r -g appuser appuser
RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8080
# Gunicorn server for the receiver
CMD ["gunicorn", "-k", "gthread", "--threads", "8", "--workers", "2", "--bind", "0.0.0.0:8080", "receive_chat_messages:app"]
