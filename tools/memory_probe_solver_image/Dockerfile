ARG PARENT_IMAGE
FROM python@sha256:7bffea15bcc3d7fb87cf10a027986203e4281e078fa2f5b234c30fca291f0834 AS task-python
COPY wheels-py39/ /wheels/
COPY requirements-py39.lock /requirements.lock
RUN python -m pip install --disable-pip-version-check --no-index --no-deps \
    --no-compile --require-hashes --find-links /wheels --requirement /requirements.lock

FROM python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c AS dependencies
COPY wheels/ /wheels/
COPY requirements.lock /requirements.lock
RUN python -m pip install --disable-pip-version-check --no-index --no-deps \
    --no-compile --require-hashes --find-links /wheels --target /dependencies \
    --requirement /requirements.lock \
    && rm -rf /dependencies/bin

FROM ${PARENT_IMAGE}
USER 0:0
COPY --from=dependencies /dependencies/ /usr/local/lib/python3.11/dist-packages/
COPY --from=task-python /usr/local/ /opt/probe-python39/
COPY --chmod=0444 agent-image-admission.json /opt/agent-memory-lab/image-admission.json
COPY --chmod=0555 pytest /usr/local/bin/pytest
RUN ln -s /opt/probe-python39/bin/python3.9 /usr/local/bin/python3.9
ENV LD_LIBRARY_PATH=/opt/probe-python39/lib
LABEL org.agent-memory-lab.purpose="memory-probe-v2-public-dependencies" \
      org.agent-memory-lab.probe-parent="sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
USER 10001:10001
WORKDIR /workspace
