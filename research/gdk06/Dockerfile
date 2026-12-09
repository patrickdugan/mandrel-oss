FROM ghcr.io/aaif-goose/goose@sha256:751c6df2387661c951fddbdacc1a4033a8cb16f454b3b1bd9db56d35d7f39107 AS goose
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d

COPY --from=goose /usr/local/bin/goose /usr/local/bin/goose
COPY --from=goose /lib/x86_64-linux-gnu/libstdc++.so.6.0.30 /lib/x86_64-linux-gnu/libstdc++.so.6
COPY --chmod=0444 relay.py /usr/local/bin/gdk06-relay.py
ENV PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
ENTRYPOINT ["python3", "/usr/local/bin/gdk06-relay.py"]
