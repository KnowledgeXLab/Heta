# Stage 1: build
FROM node:20-alpine AS builder
ARG NPM_REGISTRY=
WORKDIR /app
COPY package*.json ./
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi
RUN npm ci --include=dev && \
    if [ ! -x node_modules/.bin/tsc ] || [ ! -x node_modules/.bin/vite ]; then \
      echo ""; \
      echo "ERROR: dev deps (tsc/vite) missing after npm ci."; \
      echo "This usually means NPM_REGISTRY points to a broken mirror"; \
      echo "(e.g. registry.npmmirror.com has been observed to silently"; \
      echo "drop binaries). Rebuild with HETA_NPM_REGISTRY unset, or"; \
      echo "switch to a different mirror."; \
      exit 1; \
    fi
COPY . .
RUN npm run build

# Stage 2: serve with nginx
FROM nginx:alpine
COPY --from=builder /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
