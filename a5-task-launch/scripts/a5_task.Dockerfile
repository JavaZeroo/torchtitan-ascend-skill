ARG BASE=scratch
FROM ${BASE}
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN python3 -m venv /opt/venv
RUN --mount=type=bind,source=requirements.txt,target=/tmp/a5-requirements.txt,readonly \
    --mount=type=bind,source=wheels,target=/tmp/a5-wheels,readonly \
    if [[ -s /tmp/a5-wheels/SHA256SUMS ]]; then \
        (cd /tmp/a5-wheels && sha256sum -c SHA256SUMS) || exit; \
    fi; \
    /opt/venv/bin/python -m pip install --find-links /tmp/a5-wheels -r /tmp/a5-requirements.txt
