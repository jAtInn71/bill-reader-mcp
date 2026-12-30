FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY billreader ./billreader
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
ENV ONLINE=1 DATA_DIR=/data PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn billreader.web:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
