FROM python:3.14-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/health
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.lock
COPY health_mcp ./health_mcp
COPY app.py settings.py security.py run.py addon_logs.py log_ui.py logs.html ./
EXPOSE 8765
ENTRYPOINT ["python", "/opt/health/run.py"]
