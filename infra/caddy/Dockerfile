# syntax=docker/dockerfile:1
# Build context: repository root. Builds the web app, then serves it with Caddy.
FROM node:24-alpine AS web
WORKDIR /web
RUN corepack enable
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/web ./
ARG VITE_SUPABASE_URL=""
ARG VITE_SUPABASE_PUBLISHABLE_KEY=""
ARG VITE_ENABLE_GOOGLE_SIGNIN="false"
# Vite reads env from the repo root (envDir: '../..'); in this image the build args are
# passed as process env instead, which Vite also picks up.
ENV VITE_SUPABASE_URL=$VITE_SUPABASE_URL \
    VITE_SUPABASE_PUBLISHABLE_KEY=$VITE_SUPABASE_PUBLISHABLE_KEY \
    VITE_ENABLE_GOOGLE_SIGNIN=$VITE_ENABLE_GOOGLE_SIGNIN
RUN pnpm build

FROM caddy:2-alpine
COPY infra/caddy/Caddyfile /etc/caddy/Caddyfile
COPY --from=web /web/dist /srv
