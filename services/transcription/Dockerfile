# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
#
# Pablo Transcription Worker — faster-whisper on CUDA GPU.
# Deployed to GCE Spot T4 instances via Managed Instance Group.

FROM nvidia/cuda:12.6.3-runtime-ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps from the hashed lock (requirements.txt), compiled from
# the floors in requirements.in. --require-hashes refuses any package or
# version the lock does not name, so the image gets exactly the audited tree.
COPY requirements.txt .
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --require-hashes --only-binary :all: \
        -r requirements.txt

ENV PATH="/opt/venv/bin:$PATH"

# Bake the model into the image at a fixed path outside any home directory, so
# the worker user finds it without network. The revision is pinned to a commit
# of the model repo, so a rebuild bakes the same weights. The worker loads the
# directory by path (WHISPER_MODEL_SIZE); a model name would make the Hub
# client resolve a branch ref, which a pinned download does not record.
ARG WHISPER_MODEL_REVISION=0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf
ENV HF_HOME=/opt/models/huggingface
ENV WHISPER_MODEL_SIZE=/opt/models/whisper-large-v3-turbo
RUN python3 -c "import sys; from faster_whisper.utils import download_model; download_model('large-v3-turbo', output_dir=sys.argv[1], revision=sys.argv[2])" \
        "$WHISPER_MODEL_SIZE" "$WHISPER_MODEL_REVISION" \
    && chmod -R a+rX /opt/models \
    && echo "Model downloaded successfully"

# The running container never reaches the Hub: a missing model fails loudly.
ENV HF_HUB_OFFLINE=1

# Copy app code
COPY . .

RUN useradd --create-home --shell /bin/bash worker
USER worker

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/health')" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
