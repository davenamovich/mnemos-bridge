# Mnemos Bridge — Railway image.
# Mnemos itself is pinned to the exact commit verified locally
# (v0.6.7, Apache-2.0, github.com/Riley-Coyote/mnemos-mcp).
FROM python:3.12-slim

ADD https://github.com/Riley-Coyote/mnemos-mcp/archive/8ca8e76ce4da54d28e4b74d247b26db2fdea1238.tar.gz /tmp/mnemos.tar.gz
# Embeddings extra (Dave, 2026-12-03 — semantic recall ON): CPU-only torch
# first so pip doesn't pull the multi-GB CUDA build, then Mnemos with its
# [embeddings] extra (sentence-transformers), then the embedding model
# itself baked into the image — Mnemos loads the model local-files-only,
# so it must be present at build time, never fetched at request time.
RUN tar -xzf /tmp/mnemos.tar.gz -C /tmp \
 && pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
 && pip install --no-cache-dir "/tmp/mnemos-mcp-8ca8e76ce4da54d28e4b74d247b26db2fdea1238[embeddings]" \
 && mnemos embeddings download \
 && rm -rf /tmp/mnemos.tar.gz /tmp/mnemos-mcp-8ca8e76ce4da54d28e4b74d247b26db2fdea1238

COPY bridge.py /app/bridge.py
WORKDIR /app

ENV MNEMOS_BIN=mnemos \
    MNEMOS_DB_PATH=/data/mnemos-agent.db \
    HF_HOME=/root/.cache/huggingface

# Railway sets PORT; bridge.py reads it (default 8377).
CMD ["python", "bridge.py"]
