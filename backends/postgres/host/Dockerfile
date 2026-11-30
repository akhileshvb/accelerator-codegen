# The instance image: the stock server plus what the extension and the harnesses build with. Installing these into
# a running container would upgrade the server's files under its running postmaster.
ARG BASE_IMAGE=postgres:17
FROM ${BASE_IMAGE}
RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq postgresql-server-dev-17 build-essential cmake ninja-build patchelf \
 && rm -rf /var/lib/apt/lists/*
