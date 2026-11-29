FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir pynacl websockets google-auth requests
COPY fused_relay.py .
ENV FUSED_RELAY_DB=/data/relay.db FUSED_RELAY_PORT=8765
VOLUME /data
EXPOSE 8765
CMD ["python", "fused_relay.py"]
