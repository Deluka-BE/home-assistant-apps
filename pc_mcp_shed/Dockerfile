FROM python:3.14.4-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --only-binary=:all: mcp==1.30.0
COPY status.py /opt/status.py
COPY settings.py /opt/settings.py
COPY smoke.py /opt/smoke.py
COPY endpoint.py /opt/endpoint.py
CMD ["python", "-u", "/opt/smoke.py"]
