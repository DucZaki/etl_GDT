FROM apache/hop:2.20.0

USER root
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-pip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/hop/projects/etl
COPY requirements.txt /opt/hop/projects/etl/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /opt/hop/projects/etl/requirements.txt

COPY --chown=hop:hop . /opt/hop/projects/etl
RUN chmod +x /opt/hop/projects/etl/scripts/hop_step.sh /opt/hop/projects/etl/docker/entrypoint.sh

USER hop

ENV HOP_HOME=/opt/hop \
    HOP_PROJECT_NAME=etl \
    HOP_PROJECT_FOLDER=/opt/hop/projects/etl \
    HOP_RUN_CONFIG=local \
    HOP_STEP_RUNNER=/opt/hop/projects/etl/scripts/hop_step.sh

ENTRYPOINT ["/opt/hop/projects/etl/docker/entrypoint.sh"]
CMD ["scheduler"]
