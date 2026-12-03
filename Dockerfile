FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --create-home app
COPY app.py issuance.py ./
COPY templates templates
# Starts as root only to hand ./data (bind mount, may hold root-owned files from older versions) to the app user,
# then runs gunicorn as that user. 1 worker on purpose: preview/result state is in memory.
# Long timeout: bulk runs are synchronous.
CMD ["sh", "-c", "mkdir -p /app/data && (chown -R app:app /app/data || true) && exec setpriv --reuid=app --regid=app --init-groups env HOME=/home/app gunicorn -w 1 --threads 8 --timeout 900 -b 0.0.0.0:8100 app:app"]
