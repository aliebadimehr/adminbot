# Use official Python runtime
FROM python:3.14-slim

# Set working directory
WORKDIR /app

# Upgrade pip and install aiogram directly
RUN pip install --upgrade pip && \
    pip install --no-cache-dir aiogram==3.25.0 tzdata

# Copy application modules
COPY tg.py posts.py jobs.py ./

RUN install -d -m 0700 -o 10001 -g 10001 /data
ENV BOT_DB=/data/adminbot.db
USER 10001:10001

# Command to run bot
CMD ["python", "tg.py"]
