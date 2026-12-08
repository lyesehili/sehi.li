FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --uid 10001 --create-home audience \
    && install -d -m 0700 -o audience -g audience /state
COPY service.py .
USER audience
ENV PYTHONDONTWRITEBYTECODE=1 AUDIENCE_DB=/state/audience.sqlite
EXPOSE 8088
CMD ["uvicorn", "service:application", "--factory", "--host", "0.0.0.0", "--port", "8088", "--workers", "1", "--no-access-log"]
