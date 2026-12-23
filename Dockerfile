FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY websearch_agent ./websearch_agent
RUN pip install --no-cache-dir ".[web,service,mcp]" && useradd -r -d /data agent && mkdir -p /data && chown agent /data
USER agent
ENV WSA_RUN_DIR=/data/runs WSA_CACHE=/data/cache WSA_COST_FILE=/data/cost.jsonl PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["wsa", "serve", "--host", "0.0.0.0"]
