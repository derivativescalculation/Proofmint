# ProofMint public API + web app + indexer (read-only; no keys). Used by Railway, runs anywhere.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY indexer/requirements.txt indexer/requirements.txt
RUN pip install -r indexer/requirements.txt

COPY indexer/ indexer/
COPY reference/ reference/
COPY miner/proofminer/abi/ miner/proofminer/abi/
COPY web/ web/
COPY deployments/ deployments/

RUN useradd --create-home app && mkdir -p /data && chown app /data
USER app

EXPOSE 8080
CMD ["python", "-m", "indexer.serve"]
