# Сервис robloxsc-3d: тот же server.py + Blender для 3D Agent.
FROM python:3.11-slim

ARG BLENDER_MAJOR=4.2
ARG BLENDER_VERSION=4.2.3

RUN apt-get update && apt-get install -y --no-install-recommends \
      curl ca-certificates xz-utils \
      libx11-6 libxi6 libxxf86vm1 libxfixes3 libxrender1 libxext6 libxkbcommon0 \
      libgl1 libegl1 libsm6 libice6 libgomp1 \
  && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://download.blender.org/release/Blender${BLENDER_MAJOR}/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
      | tar -xJ -C /opt \
  && ln -s "/opt/blender-${BLENDER_VERSION}-linux-x64/blender" /usr/local/bin/blender \
  && blender -b --factory-startup -v | head -1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

ENV BLENDER_BIN=/usr/local/bin/blender PYTHONUNBUFFERED=1
# один процесс: очередь задач хранится в памяти
CMD gunicorn server:app --workers 1 --worker-class gthread --threads 8 --timeout 900 --bind 0.0.0.0:${PORT:-10000}
