FROM python:3.13-slim-bookworm
LABEL app=awin-affiliate-bot
LABEL org.opencontainers.image.source=https://github.com/Duy-Phan96/awin-discord-bot
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY awin_bot/ ./awin_bot/
RUN pip install --no-cache-dir .
# compose.yaml sets the account of the server.
USER 65534:65534
# Python turns this signal into a clean shutdown.
STOPSIGNAL SIGINT
CMD ["python", "-m", "awin_bot"]
