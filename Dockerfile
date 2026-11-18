# Mnemos Bridge — Railway image.
# Mnemos itself is pinned to the exact commit verified locally
# (v0.6.7, Apache-2.0, github.com/Riley-Coyote/mnemos-mcp).
FROM python:3.12-slim

ADD https://github.com/Riley-Coyote/mnemos-mcp/archive/8ca8e76ce4da54d28e4b74d247b26db2fdea1238.tar.gz /tmp/mnemos.tar.gz
RUN tar -xzf /tmp/mnemos.tar.gz -C /tmp \
 && pip install --no-cache-dir /tmp/mnemos-mcp-8ca8e76ce4da54d28e4b74d247b26db2fdea1238 \
 && rm -rf /tmp/mnemos.tar.gz /tmp/mnemos-mcp-8ca8e76ce4da54d28e4b74d247b26db2fdea1238

COPY bridge.py /app/bridge.py
WORKDIR /app

ENV MNEMOS_BIN=mnemos \
    MNEMOS_DB_PATH=/data/mnemos-agent.db

# Railway sets PORT; bridge.py reads it (default 8377).
CMD ["python", "bridge.py"]
