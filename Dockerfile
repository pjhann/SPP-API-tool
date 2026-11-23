FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py issuance.py ./
COPY templates templates
# 1 worker on purpose: preview/result state is in memory. Long timeout: bulk runs are synchronous.
CMD ["gunicorn", "-w", "1", "--threads", "8", "--timeout", "900", "-b", "0.0.0.0:8000", "app:app"]
