# syntax=docker/dockerfile:1.7
# TaskForge AI — Production Frontend + Edge Nginx Image (ARM64/AMD64 compatible)

FROM node:22-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY index.html tsconfig.json tsconfig.node.json vite.config.ts tailwind.config.ts postcss.config.cjs ./
COPY src ./src
# vite.config.ts statically imports ./mock/devApiPlugin (only enabled in mode=mock).
# Only /app/dist is copied to the runtime stage; mock code never enters the production bundle.
COPY mock ./mock

# Production build only (mode=production; devMockPlugin is never loaded).
ARG VITE_API_BASE_URL=/api/v1
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}

RUN npm run build

FROM nginx:1.30.9-alpine AS runtime

RUN rm -f /etc/nginx/conf.d/default.conf

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["wget", "-qO-", "http://127.0.0.1:80/"]
