# GiraMCP als Container (stdio). Konfig wird beim Start eingebunden, nie ins Image kopiert:
#   docker run -i --rm --network host -v /pfad/config.toml:/config/config.toml:ro gira-mcp:local
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY gira_mcp ./gira_mcp
RUN pip install --no-cache-dir . && useradd -r gira
USER gira
ENTRYPOINT ["python", "-m", "gira_mcp"]
CMD ["/config/config.toml"]
