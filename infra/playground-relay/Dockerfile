ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}
USER root
RUN python3 -m pip install --no-cache-dir --target=/opt/connector/lib websockets==15.0.1
COPY connector.py /opt/connector/connector.py
ENV PYTHONPATH=/opt/connector/lib PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
ENTRYPOINT ["python3","/opt/connector/connector.py"]
