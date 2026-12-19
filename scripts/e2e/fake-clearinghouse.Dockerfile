# The fake clearinghouse for the end-to-end stack (docker-compose.e2e.yml).
# Build context is the repository root so the recorded vendor responses can
# be copied in next to the script.
FROM mirror.gcr.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Same major versions the backend resolves, so the fake and the adapter it
# stands in for parse JSON the same way.
RUN pip install --no-cache-dir "fastapi==0.141.1" "uvicorn==0.51.0" "httpx==0.28.1"

# The base image has no unprivileged user; the fake needs no privileges.
RUN useradd --create-home --uid 10001 fake

WORKDIR /srv
COPY --chown=fake:fake scripts/fake_clearinghouse.py scripts/fake_clearinghouse_eligibility.py ./
COPY --chown=fake:fake backend/tests/fixtures/clearinghouse ./fixtures

USER fake

EXPOSE 8080

CMD ["uvicorn", "fake_clearinghouse:app", "--host", "0.0.0.0", "--port", "8080", "--log-level", "warning"]
