ARG PARENT_IMAGE
FROM python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c AS dependencies
COPY wheels/ /wheels/
COPY requirements.lock /requirements.lock
RUN python -m pip install --disable-pip-version-check --no-index --no-deps \
    --no-compile --require-hashes --find-links /wheels --target /dependencies \
    --requirement /requirements.lock && rm -rf /dependencies/bin

FROM ${PARENT_IMAGE}
USER 0:0
COPY --from=dependencies /dependencies/ /usr/local/lib/python3.11/dist-packages/
COPY --from=dependencies /dependencies/ /opt/probe-python39/lib/python3.9/site-packages/
COPY --chmod=0444 agent-image-admission.json /opt/agent-memory-lab/image-admission.json
LABEL org.agent-memory-lab.purpose="memory-probe-v2-django-public-dependencies" \
      org.agent-memory-lab.probe-parent="sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
USER 10001:10001
WORKDIR /workspace
