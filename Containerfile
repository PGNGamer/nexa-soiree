# Kuraboshi Soirée: the operating system image.
# Built by .github/workflows/build.yml. To build by hand:
#   sudo podman build -t kuraboshi-soiree .
ARG FEDORA=45
FROM scratch AS ctx
COPY build_files /build_files
COPY system_files /system_files

FROM quay.io/fedora/fedora-bootc:${FEDORA}
ARG FEDORA=45
# "standard" suits AMD and Intel. "nvidia" adds NVIDIA's driver.
ARG GPU=standard
RUN --mount=type=bind,from=ctx,source=/,target=/ctx \
    --mount=type=tmpfs,dst=/tmp \
    bash /ctx/build_files/build.sh "${GPU}"
RUN bootc container lint
