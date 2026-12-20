# The stand-in Google (OAuth + Calendar v3, and Drive) for the end-to-end stack
# (docker-compose.e2e.yml). Build context is the repository root, matching
# the other fakes.
FROM mirror.gcr.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Same versions the backend resolves: dateutil expands a recurring series
# here by the same rules the backend reads one with.
RUN pip install --no-cache-dir \
    "fastapi==0.141.1" "uvicorn==0.51.0" "python-multipart==0.0.32" "python-dateutil==2.9.0.post0"

# The base image has no unprivileged user; the fake needs no privileges.
RUN useradd --create-home --uid 10001 fake

WORKDIR /srv
# fake_google_drive.py is the Drive stand-in, run from the same image.
COPY --chown=fake:fake scripts/e2e/fake_google.py scripts/e2e/fake_google_drive.py ./

USER fake

EXPOSE 8090

CMD ["uvicorn", "fake_google:app", "--host", "0.0.0.0", "--port", "8090", "--log-level", "warning"]
