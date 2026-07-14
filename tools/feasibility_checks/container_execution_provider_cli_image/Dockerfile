FROM node@sha256:33cf7f057918860b043c307751ef621d74ac96f875b79b6724dcebf2dfd0db6d

RUN npm install --global --no-audit --no-fund \
        @anthropic-ai/claude-code@2.1.185 \
        @openai/codex@0.144.1 \
    && npm cache clean --force \
    && useradd --create-home --home-dir /home/agent --uid 10001 agent

USER 10001:10001
WORKDIR /workspace

ENV CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
    DISABLE_AUTOUPDATER=1 \
    HOME=/home/agent

CMD ["sh"]
