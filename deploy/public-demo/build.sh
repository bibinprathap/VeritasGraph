#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
# Only ship source files. Exclude local databases, .env, credentials and logs.
{
    git ls-files -z -- 'studio_api/*.py' 'veritasgraph/*.py' 'veritasgraph_mcp/*.py' 'veritasgraph/structured/prompts/*.md'
    printf '%s\0' demos/agent-studio/index.html deploy/public-demo/{Dockerfile,demo.py}
} | tar --null -T - -cf - | docker build -f deploy/public-demo/Dockerfile -t veritasgraph-public:local -
