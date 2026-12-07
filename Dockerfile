FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    ENGINE_HOST=0.0.0.0 \
    ENGINE_PORT=8765 \
    DESIGN_ENGINE_URL=http://127.0.0.1:8765

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk \
    fontconfig \
    ffmpeg \
    ca-certificates \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && python -m playwright install --with-deps chromium

COPY . /app
RUN mkdir -p /app/outputs/assets /app/assets/fonts /app/assets/js /app/brand_kits /app/web

EXPOSE 8765

CMD ["uvicorn", "core.server:app", "--host", "0.0.0.0", "--port", "8765"]
