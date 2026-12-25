FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY twiggy ./twiggy
COPY web ./web
COPY data ./data
RUN useradd -m -u 10001 twiggy && mkdir /app/state && chown twiggy:twiggy /app/state
USER twiggy
ENV PYTHONUNBUFFERED=1 TWIGGY_DB=/app/state/twiggy.db PORT=8000
EXPOSE 8000
CMD ["sh","-c","export TWIGGY_INTERNAL_URL=http://127.0.0.1:${PORT:-8000}; exec uvicorn twiggy.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
