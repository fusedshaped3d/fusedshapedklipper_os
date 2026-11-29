FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pynacl websockets google-auth requests
COPY relay/fused_relay.py .
COPY app ./app
ENV FUSED_APP_DIR=/app/app
ENV FUSED_RELAY_DB=/data/relay.db FUSED_RELAY_PORT=8765
VOLUME /data
EXPOSE 8765
CMD ["python", "fused_relay.py"]
