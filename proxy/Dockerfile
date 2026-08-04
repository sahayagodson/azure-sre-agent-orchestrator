FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY auth.py .
COPY images.py .
COPY sessions.py .

EXPOSE 3978

CMD ["python", "app.py"]
