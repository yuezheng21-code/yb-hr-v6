FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin wms
COPY main.py manage.py ./
COPY ext ./ext
COPY static ./static
# Code stays root-owned; the app user may only create files (e.g. a local SQLite DB) in /app.
RUN chown wms:wms /app
USER wms
EXPOSE 10000
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
