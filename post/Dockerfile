# post/Dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY post_chat_messages.py ./

# Create a non-root user to run the application
RUN groupadd -r appuser && useradd -r -g appuser appuser
RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 9090
# Gunicorn server for the poster service; CLI still available via "python post_chat_messages.py post ..."
CMD ["gunicorn", "-k", "gthread", "--threads", "4", "--workers", "1", "--bind", "0.0.0.0:9090", "post_chat_messages:app"]
