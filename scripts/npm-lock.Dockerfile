# Generates package-lock.json for a Node project without a local Node installation:
#   docker build -f scripts/npm-lock.Dockerfile --output type=local,dest=<dir> <project-dir>
FROM node:22-alpine AS lock
WORKDIR /p
COPY package.json ./
RUN npm install --package-lock-only --ignore-scripts --no-audit --no-fund

FROM scratch
COPY --from=lock /p/package-lock.json /
