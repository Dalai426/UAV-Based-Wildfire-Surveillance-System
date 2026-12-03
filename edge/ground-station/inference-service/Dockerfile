FROM python:3.12-slim

WORKDIR /app

COPY inference-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY inference-service/inference.py inference-service/main.py ./
COPY shared_logger ./shared_logger

CMD ["python", "main.py"]