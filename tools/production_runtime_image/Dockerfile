ARG PYTHON_BUILDER_IMAGE=python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c
ARG PROVIDER_BASE_IMAGE=agent-memory-lab-provider-cli-feasibility@sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc
ARG EVALUATOR_BASE_IMAGE=swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f

FROM ${PYTHON_BUILDER_IMAGE} AS artifact-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=0

WORKDIR /build
COPY requirements.lock /build/requirements.lock
RUN python -m pip install \
        --disable-pip-version-check \
        --no-cache-dir \
        --no-compile \
        --no-deps \
        --only-binary=:all: \
        --require-hashes \
        --target /build/dependencies \
        --requirement /build/requirements.lock

ADD ai-wiki-toolkit-b6607b0.tar /build/source/
COPY assemble_ai_wiki.py deterministic_zipapp.py /build/scripts/
RUN python /build/scripts/assemble_ai_wiki.py \
        --archive-root /build/source/ai-wiki-toolkit-b6607b0 \
        --dependency-root /build/dependencies \
        --output-root /build/application
RUN python /build/scripts/deterministic_zipapp.py \
        --source-root /build/application \
        --output /build/output-one/aiwiki-toolkit.pyz \
        --contract-output /build/output-one/tool-contract.json \
        --source-revision b6607b01140b095481a0aeaf733ae8553fea94e9 \
        --source-archive-sha256 727a8a7930b6d00b8c1a5c8a678eb5e2a00af2b93e8f3317735fefd3fd93aebd \
        --version 0.1.40
RUN python /build/scripts/deterministic_zipapp.py \
        --source-root /build/application \
        --output /build/output-two/aiwiki-toolkit.pyz \
        --contract-output /build/output-two/tool-contract.json \
        --source-revision b6607b01140b095481a0aeaf733ae8553fea94e9 \
        --source-archive-sha256 727a8a7930b6d00b8c1a5c8a678eb5e2a00af2b93e8f3317735fefd3fd93aebd \
        --version 0.1.40

FROM scratch AS unpinned-artifact-export
COPY --from=artifact-builder /build/output-one/aiwiki-toolkit.pyz /aiwiki-toolkit.pyz
COPY --from=artifact-builder /build/output-one/tool-contract.json /tool-contract.json

FROM artifact-builder AS verified-artifact-builder
COPY production-image.lock.json validate_build_outputs.py /build/verification/
RUN python /build/verification/validate_build_outputs.py \
        --first-artifact /build/output-one/aiwiki-toolkit.pyz \
        --second-artifact /build/output-two/aiwiki-toolkit.pyz \
        --first-contract /build/output-one/tool-contract.json \
        --second-contract /build/output-two/tool-contract.json \
        --lock /build/verification/production-image.lock.json

FROM ${PROVIDER_BASE_IMAGE} AS production-runtime

ARG HARNESS_SOURCE_SHA256
ARG AI_WIKI_ARTIFACT_SHA256
USER 0:0

RUN test -n "${HARNESS_SOURCE_SHA256}" \
    && test -n "${AI_WIKI_ARTIFACT_SHA256}" \
    && mkdir -p \
        /opt/agent-memory-lab/harness-src \
        /opt/agent-memory-lab/bin \
        /opt/agent-memory-lab/hook-input \
        /opt/agent-memory-lab/raw-tools \
        /opt/agent-memory-lab/runtime \
    && ln -s /usr/bin/python3 /usr/local/bin/python

COPY harness-src/ /opt/agent-memory-lab/harness-src/
COPY --from=verified-artifact-builder --chmod=0555 \
    /build/output-one/aiwiki-toolkit.pyz \
    /opt/agent-memory-lab/raw-tools/aiwiki-toolkit.pyz
COPY --from=verified-artifact-builder --chmod=0444 \
    /build/output-one/tool-contract.json \
    /opt/agent-memory-lab/tool-contract.json
COPY --chmod=0555 runtime/aiwiki_toolkit_client.py /usr/local/bin/aiwiki-toolkit
COPY --chmod=0444 runtime/aiwiki_toolkit_mediator_server.py \
    /opt/agent-memory-lab/runtime/aiwiki_toolkit_mediator_server.py
COPY --chmod=0555 runtime/hook_dispatch_client.py \
    /opt/agent-memory-lab/bin/hook-dispatch-relay
COPY --chmod=0444 runtime/hook_dispatch_mediator_server.py \
    /opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py
COPY --chmod=0444 agent-image-admission.json \
    /opt/agent-memory-lab/image-admission.json

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/agent-memory-lab/harness-src

LABEL org.agent-memory-lab.image-role="formal-agent-runtime" \
    org.agent-memory-lab.target-platform="linux/arm64" \
    org.agent-memory-lab.provider-base-image="agent-memory-lab-provider-cli-feasibility@sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc" \
    org.agent-memory-lab.python-builder-image="python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c" \
    org.agent-memory-lab.ai-wiki-commit="b6607b01140b095481a0aeaf733ae8553fea94e9" \
    org.agent-memory-lab.ai-wiki-archive-sha256="727a8a7930b6d00b8c1a5c8a678eb5e2a00af2b93e8f3317735fefd3fd93aebd" \
    org.agent-memory-lab.ai-wiki-artifact-sha256="${AI_WIKI_ARTIFACT_SHA256}" \
    org.agent-memory-lab.harness-source-sha256="${HARNESS_SOURCE_SHA256}" \
    org.agent-memory-lab.tool-surface="aiwiki-toolkit:record-reuse,record-reuse-check"

USER 10001:10001
WORKDIR /workspace
CMD ["sh"]

FROM ${EVALUATOR_BASE_IMAGE} AS production-evaluator

USER 0:0
RUN mkdir -p /opt/agent-memory-lab
COPY --chmod=0444 evaluator-image-admission.json \
    /opt/agent-memory-lab/image-admission.json

LABEL org.agent-memory-lab.image-role="formal-evaluator-runtime" \
    org.agent-memory-lab.target-platform="linux/arm64" \
    org.agent-memory-lab.evaluator-base-image="swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f"

USER 65534:65534
WORKDIR /workspace
