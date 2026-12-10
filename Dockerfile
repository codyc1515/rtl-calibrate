# Debian multiarch images support native AMD64 and ARM64 builds.
ARG DEBIAN_IMAGE=debian:bookworm-slim
FROM ${DEBIAN_IMAGE} AS backend
ARG LTE_REPOSITORY=https://github.com/Evrytania/LTE-Cell-Scanner.git
# Audited revision, overridable deliberately; patcher rejects incompatible sources.
ARG LTE_REF=5fa3df8a5d915c73cacea843021ce0c5b317522f
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git cmake g++ make pkg-config python3 libitpp-dev \
    libfftw3-dev librtlsdr-dev libboost-thread-dev libboost-system-dev \
    liblapack-dev libncurses-dev && rm -rf /var/lib/apt/lists/*
RUN git init /src && git -C /src remote add origin "${LTE_REPOSITORY}" \
    && git -C /src fetch --depth 1 origin "${LTE_REF}" && git -C /src checkout FETCH_HEAD \
    && git -C /src rev-parse HEAD > /src/UPSTREAM_REVISION
COPY native/patch_backend.py /patch_backend.py
RUN python3 /patch_backend.py /src \
    && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /build --parallel 2

FROM ${DEBIAN_IMAGE} AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 libitpp8v5 libfftw3-double3 librtlsdr0 libboost-thread1.74.0 \
    libboost-system1.74.0 liblapack3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home calibrate && mkdir /data && chown calibrate:calibrate /data
COPY --from=backend /build/CellSearch /usr/local/bin/CellSearch
# Ship corresponding patched upstream source and license for AGPL compliance.
COPY --from=backend /src /usr/local/share/rtl-calibrate/lte-source
WORKDIR /app
COPY rtl_calibrate /app/rtl_calibrate
COPY LICENSE README.md /usr/local/share/rtl-calibrate/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
USER 10001:10001
VOLUME ["/data"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python3", "-m", "rtl_calibrate.cli", "health"]
ENTRYPOINT ["python3", "-m", "rtl_calibrate.cli"]
CMD ["daemon"]

FROM runtime AS test
USER root
COPY tests /app/tests
RUN python3 -m unittest discover -s tests -v
USER 10001:10001

FROM runtime AS production
