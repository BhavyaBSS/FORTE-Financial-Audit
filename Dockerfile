# 1. Build the React frontend with live API mode enabled
FROM node:20-slim AS web
WORKDIR /web
COPY frontend/forte-frontend/package*.json ./
RUN npm ci
COPY frontend/forte-frontend/ ./
ENV VITE_USE_MOCK=false
RUN npm run build

# 2. Backend + Python ML/RAG stack
FROM python:3.12-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY frontend/forte-backend/requirements.txt /app/frontend/forte-backend/requirements.txt
RUN pip install --no-cache-dir -r /app/frontend/forte-backend/requirements.txt

COPY frontend/forte-backend/ /app/frontend/forte-backend/
COPY --from=web /web/dist /app/frontend/forte-frontend/dist

WORKDIR /app/frontend/forte-backend
EXPOSE 7860
CMD ["sh", "-c", "uvicorn forte_api.main:app --host 0.0.0.0 --port ${PORT:-7860}"]