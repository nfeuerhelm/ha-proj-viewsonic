# Fake ViewSonic projector. Build from the repo root:
#   docker build -f mock_projector/Dockerfile -t viewsonic-mock-projector .
FROM python:3.14-slim

WORKDIR /app
COPY mock_projector/ ./mock_projector/

# 4661: projector LAN control port. 8080: HTTP control API (state and fault injection).
EXPOSE 4661 8080

HEALTHCHECK --interval=2s --timeout=2s --retries=15 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"

ENTRYPOINT ["python", "-m", "mock_projector"]
