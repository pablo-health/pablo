# Firebase Auth emulator for the end-to-end stack (docker-compose.e2e.yml).
#
# Only the auth emulator runs, which is pure Node: no JVM, unlike the
# Firestore and database emulators. The firebase-tools version is pinned so
# the emulator's token shapes don't drift under the suite.
FROM mirror.gcr.io/library/node:26-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818

RUN npm install -g firebase-tools@15.29.0

# The emulator writes its debug logs into the working directory, so the
# unprivileged user the image ships with must own it.
WORKDIR /srv
COPY --chown=node:node firebase.json ./
RUN chown node:node /srv

USER node

EXPOSE 9099

# A "demo-" project id needs no credentials and never reaches Google.
CMD ["firebase", "emulators:start", "--only", "auth", "--project", "demo-pablo-e2e"]
