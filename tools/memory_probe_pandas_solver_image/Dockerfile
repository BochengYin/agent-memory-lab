ARG PARENT_IMAGE
ARG PANDAS_EVALUATOR_IMAGE
FROM ${PANDAS_EVALUATOR_IMAGE} AS runtime-extractor
USER 0:0
COPY extract_runtime.py /extract_runtime.py
RUN python /extract_runtime.py

FROM ${PARENT_IMAGE}
USER 0:0
# This stage receives neither the evaluator layers nor its installed Pandas sources.
RUN rm -rf /usr/local/lib/python3.11/dist-packages/pytz \
    /usr/local/lib/python3.11/dist-packages/pytz-*.dist-info
COPY --from=runtime-extractor /export/dependencies/ /usr/local/lib/python3.11/dist-packages/
COPY --from=runtime-extractor /export/native/ /opt/probe-pandas-native/
COPY --from=runtime-extractor /export/extracted-files.json /opt/probe-pandas-evidence/extracted-files.json
COPY --chmod=0444 probe_pandas_native.py /usr/local/lib/python3.11/dist-packages/probe_pandas_native.py
COPY --chmod=0444 probe-pandas-native.pth /usr/local/lib/python3.11/dist-packages/probe-pandas-native.pth
COPY --chmod=0444 agent-image-admission.json /opt/agent-memory-lab/image-admission.json
LABEL org.agent-memory-lab.purpose="memory-probe-pandas-offline-candidate-runtime" \
      org.agent-memory-lab.pandas-upstream-revision="82fa27153e5b646ecdb78cfc6ecf3e1750443892"
USER 10001:10001
WORKDIR /workspace
