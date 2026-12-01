# syntax=docker/dockerfile:1.7
# Builds the chat widget bundle and the admin dashboard; serves both as static files (non-root).
# Build context: repository root.

FROM node:22-alpine AS widget
WORKDIR /repo/chat-widget
COPY chat-widget/package.json chat-widget/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY chat-widget/ ./
RUN npm run typecheck && npm run build && npm test

FROM node:22-alpine AS admin
WORKDIR /repo/admin-frontend
COPY admin-frontend/package.json admin-frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY chat-widget/src /repo/chat-widget/src
COPY admin-frontend/ ./
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
COPY admin-frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=admin /repo/admin-frontend/dist /usr/share/nginx/html
COPY --from=widget /repo/chat-widget/dist/pmij-chat-widget.min.js /repo/chat-widget/dist/pmij-chat-widget.min.js.map /repo/chat-widget/dist/pmij-chat-widget.js /usr/share/nginx/html/widget/
COPY chat-widget/demo/ /usr/share/nginx/html/demo/
EXPOSE 8080
