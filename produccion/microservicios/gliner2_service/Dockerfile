FROM pytorch/pytorch:2.4.0-cuda12.1-cudnn8-runtime

WORKDIR /app

RUN apt-get update && apt-get install -y \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir transformers==4.44.2 && \
    pip install --no-cache-dir -r requirements.txt

COPY server.py .

EXPOSE 8300

HEALTHCHECK --interval=30s --timeout=10s --start-period=2m --retries=3 \
    CMD curl -f http://localhost:8300/health || exit 1

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8300", "--workers", "2"]
