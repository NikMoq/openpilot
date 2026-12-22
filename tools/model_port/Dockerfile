# Test image for the openpilot 1.0 model port: tinygrad on CPU needs clang.
# Same Python minor version (3.12) and package versions as the camera test image.
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PYTHONDONTWRITEBYTECODE=1
RUN apt-get -o Acquire::Retries=5 update && apt-get -o Acquire::Retries=5 install -y --no-install-recommends clang python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir --disable-pip-version-check \
    pytest==8.4.1 numpy==2.3.2 pycapnp==2.0.0 pyzmq==27.0.2 zstandard \
    requests==2.32.5 pycryptodome==3.23.0 smbus2 psutil setproctitle tqdm crcmod-plus pycryptodome
ENV PATH=/venv/bin:$PATH
