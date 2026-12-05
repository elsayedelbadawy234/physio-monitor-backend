FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 4000
CMD ["sh", "-c", "python -m scripts.migrate && python -m uvicorn app.main:app --host 0.0.0.0 --port 4000"]
