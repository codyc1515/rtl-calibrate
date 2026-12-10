# Debian multiarch images support native AMD64 and ARM64 builds.
ARG DEBIAN_IMAGE=debian:bookworm-slim
FROM ${DEBIAN_IMAGE} AS backend
ARG LTE_REPOSITORY=https://github.com/Evrytania/LTE-Cell-Scanner.git
# Audited revision, overridable deliberately; patcher rejects incompatible sources.
ARG LTE_REF=5fa3df8a5d915c73cacea843021ce0c5b317522f
ARG BUILD_JOBS=2
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git cmake g++ make pkg-config python3 xz-utils libitpp-dev \
    libfftw3-dev librtlsdr-dev libboost-thread-dev libboost-system-dev \
    liblapack-dev libncurses-dev && rm -rf /var/lib/apt/lists/*
RUN git init /src && git -C /src remote add origin "${LTE_REPOSITORY}" \
    && git -C /src fetch --depth 1 origin "${LTE_REF}" && git -C /src checkout FETCH_HEAD \
    && git -C /src rev-parse HEAD > /src/UPSTREAM_REVISION \
    && rm -rf /src/.git
COPY native/patch_backend.py /patch_backend.py
RUN python3 /patch_backend.py /src \
    && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build /build --parallel "${BUILD_JOBS}" \
    && cmake --install /build --prefix /artifacts --strip

# Keep corresponding source and rebuild scripts, compressed without captured IQ.
# Copies after compilation let application/doc changes reuse the native build.
COPY Dockerfile pyproject.toml LICENSE README.md /source/
COPY native /source/native
COPY rtl_calibrate /source/rtl_calibrate
COPY tests /source/tests
RUN cp -a /src /source/lte-source \
    && find /source/lte-source -name '*.it' -type f -delete \
    && tar -cJf /artifacts/corresponding-source.tar.xz -C /source .

FROM ${DEBIAN_IMAGE} AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 rtl-sdr libitpp8v5 libfftw3-double3 librtlsdr0 libboost-thread1.74.0 \
    libboost-system1.74.0 liblapack3 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home calibrate && mkdir /data && chown calibrate:calibrate /data
COPY --from=backend /artifacts/bin/CellSearch /usr/local/bin/CellSearch
COPY --from=backend /artifacts/corresponding-source.tar.xz /usr/local/share/rtl-calibrate/
ARG APP_REVISION=source
ENV APP_REVISION=${APP_REVISION}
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
# Real IQ lives only in the test target; never in the production image.
COPY --from=backend /src/test/capbuf_0000.it /usr/local/share/rtl-calibrate/lte-source/test/capbuf_0000.it
COPY tests /app/tests
RUN test -s /usr/local/share/rtl-calibrate/lte-source/test/capbuf_0000.it \
    && python3 -m unittest discover -s tests -v
USER 10001:10001

FROM runtime AS production
