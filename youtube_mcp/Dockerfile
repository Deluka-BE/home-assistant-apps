FROM python:3.14.4-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/youtube
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY app ./app
RUN chmod 0700 app/*.py && chmod 0555 app/profile_worker.py
CMD ["python", "-m", "app.http"]
