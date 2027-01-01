# AGaMEMnon v0.5.0's Linux nextpnr links against Boost 1.83.
FROM ubuntu:24.04 AS nextpnr-runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    libboost-program-options1.83.0 libboost-thread1.83.0

FROM ubuntu:26.04
COPY --from=nextpnr-runtime /usr/lib/x86_64-linux-gnu/libboost_*.so.1.83.0 /usr/local/lib/
RUN ldconfig && apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pytest && rm -rf /var/lib/apt/lists/*
