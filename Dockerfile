# AirbandStudio in one image: the web app, the patched RTLSDR-Airband receiver and Icecast.

FROM mirror.gcr.io/library/debian:trixie-slim AS engine
ARG RTLSDR_AIRBAND_REPO=https://github.com/rtl-airband/RTLSDR-Airband.git
ARG RTLSDR_AIRBAND_TAG=v7.0.1
ARG RTLSDR_AIRBAND_COMMIT=040caa693207e7fca0ef9fb2bc1048ea71bdc3f8
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates cmake g++ git libconfig++-dev libfftw3-dev libmp3lame-dev \
        librtlsdr-dev libshout3-dev make nlohmann-json3-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "$RTLSDR_AIRBAND_TAG" "$RTLSDR_AIRBAND_REPO" /src \
    && test "$(git -C /src rev-parse HEAD)" = "$RTLSDR_AIRBAND_COMMIT"
COPY engine/patches /patches
# git apply fails the build when a patch stops applying.
RUN git -C /src apply --verbose /patches/*.patch
# PLATFORM=generic keeps the binary portable across arm64 boards. Upstream hardcodes -Werror,
# which newer compilers trip over. Its version script needs the source as working directory.
WORKDIR /src
RUN sed -i 's/ -Werror"/"/; s/CMAKE_COMPILE_WARNING_AS_ERROR ON/CMAKE_COMPILE_WARNING_AS_ERROR OFF/' \
        CMakeLists.txt \
    && cmake -S . -B /build -DCMAKE_BUILD_TYPE=Release -DPLATFORM=generic \
        -DSOAPYSDR=OFF -DPULSEAUDIO=OFF \
    && cmake --build /build -j"$(nproc)" \
    && cmake --install /build

FROM mirror.gcr.io/library/node:24-slim AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM mirror.gcr.io/library/python:3.12-slim-trixie AS deps
RUN pip install --no-cache-dir uv==0.13.16
WORKDIR /app
COPY control/pyproject.toml control/uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project -o requirements.txt \
    && uv venv /venv && uv pip install --python /venv/bin/python -r requirements.txt

# Airport frequencies from OurAirports (public domain), fetched afresh by every build.
FROM mirror.gcr.io/library/python:3.12-slim-trixie AS airports
ADD https://davidmegginson.github.io/ourairports-data/airports.csv \
    https://davidmegginson.github.io/ourairports-data/airport-frequencies.csv /csv/
COPY control/airband_control/airports.py /airports.py
RUN python /airports.py /csv /airports.db

FROM mirror.gcr.io/library/python:3.12-slim-trixie AS app
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        icecast2 libconfig++11 libfftw3-single3 libmp3lame0 librtlsdr0 libshout3 tini \
    && rm -rf /var/lib/apt/lists/*
COPY --from=engine /usr/local/bin/rtl_airband /usr/local/bin/rtl_airband
COPY --from=deps /venv /venv
COPY --from=ui /ui/build /app/ui
COPY control/airband_control /app/airband_control
COPY --from=airports /airports.db /app/airports.db
COPY engine/supervise.sh /usr/local/bin/supervise
COPY deploy/start.sh /usr/local/bin/start
RUN chmod 0755 /usr/local/bin/supervise /usr/local/bin/start \
    && useradd --uid 10001 --create-home airband \
    && install -d -o 10001 -g 10001 /data /run/airband
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 AIRBAND_UI=/app/ui
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s \
    CMD ["/venv/bin/python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/health')"]
ENTRYPOINT ["tini", "--", "start"]

# Protocol tests against the patched engine: docker build --target contract .
FROM app AS contract
COPY tests/contract/contract.py /contract.py
RUN python3 /contract.py --engine rtl_airband && touch /contract-passed

FROM app
