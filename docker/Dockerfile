# Build: docker build -t hop-etl:latest -f docker/Dockerfile .
# Run:   docker compose -f docker/compose.yaml up
FROM apache/hop:2.20.0

COPY --chown=hop:hop project-config.json /opt/hop/projects/etl/
COPY --chown=hop:hop pipelines/drive/01_check_drive.hpl /opt/hop/projects/etl/pipelines/drive/
COPY --chown=hop:hop metadata/pipeline-run-configuration/ /opt/hop/projects/etl/metadata/pipeline-run-configuration/
COPY --chown=hop:hop metadata/execution-data-profile/ /opt/hop/projects/etl/metadata/execution-data-profile/
COPY --chown=hop:hop metadata/execution-info-location/ /opt/hop/projects/etl/metadata/execution-info-location/

ENV HOP_PROJECT_NAME=etl \
    HOP_PROJECT_FOLDER=/opt/hop/projects/etl \
    HOP_FILE_PATH=/opt/hop/projects/etl/pipelines/drive/01_check_drive.hpl \
    HOP_RUN_CONFIG=local
