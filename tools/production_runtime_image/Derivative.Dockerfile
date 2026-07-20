ARG PARENT_IMAGE
FROM ${PARENT_IMAGE}

ARG HARNESS_SOURCE_SHA256
ARG PARENT_IMAGE_CONTENT_ID
ARG SOURCE_DATE_EPOCH

USER 0:0
COPY --from=current-harness --chmod=0444 \
    agent_memory_lab/execution/host_deadline.py \
    /opt/agent-memory-lab/harness-src/agent_memory_lab/execution/host_deadline.py

LABEL org.agent-memory-lab.harness-source-sha256="${HARNESS_SOURCE_SHA256}" \
    org.agent-memory-lab.parent-runtime-image-content-id="${PARENT_IMAGE_CONTENT_ID}"

USER 10001:10001
