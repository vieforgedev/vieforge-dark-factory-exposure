FROM python:3.12-slim

WORKDIR /app

COPY app/ /app/app/

ENV EXPOSURE_DATA_DIR=/data
VOLUME /data

EXPOSE 8080

CMD ["python", "-m", "app.main"]
