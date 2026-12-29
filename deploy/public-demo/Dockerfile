# Build the local runtime first using veritasgraph_mcp/Dockerfile.
FROM veritasgraph-mcp:local-check
WORKDIR /demo
COPY studio_api/ studio_api/
COPY veritasgraph/ veritasgraph/
COPY veritasgraph_mcp/ veritasgraph_mcp/
COPY demos/agent-studio/index.html demos/agent-studio/index.html
COPY deploy/public-demo/demo.py .
ENV VERITASGRAPH_MCP_MODE=admin STUDIO_DATA_DIR=/data HOME=/tmp
ENTRYPOINT ["python", "demo.py"]
