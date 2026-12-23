FROM python:3.14.4-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --only-binary=:all: mcp==1.30.0
COPY status.py /opt/status.py
COPY settings.py /opt/settings.py
COPY smoke.py /opt/smoke.py
COPY endpoint.py /opt/endpoint.py
COPY device_actions.py /opt/device_actions.py
COPY devices.py /opt/devices.py
COPY windows_transport.py /opt/windows_transport.py
COPY admin_ui.py /opt/admin_ui.py
COPY connection.py /opt/connection.py
COPY hub_setup.py /opt/hub_setup.py
COPY automatic_sleep.py /opt/automatic_sleep.py
COPY wake_hold.py /opt/wake_hold.py
CMD ["python", "-u", "/opt/smoke.py"]
