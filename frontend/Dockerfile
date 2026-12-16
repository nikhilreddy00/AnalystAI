# The web app, built once into its image (1b-3b-2-4): `next build` needs the devDependencies and
# ~1.1 GiB, so it runs here, never in the running container (compose limits that to what
# `next start` holds). NEXT_PUBLIC_* are inlined into the browser bundle at build time: compose
# passes them as build args. Both stages pinned by the multi-arch digest the limit was measured on.
FROM node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293 AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# public by design (the browser gets them); never a secret here: build args stay in the history
ARG NEXT_PUBLIC_API_URL
ARG NEXT_PUBLIC_SUPABASE_URL
ARG NEXT_PUBLIC_SUPABASE_ANON_KEY
RUN npm run build && npm prune --omit=dev

FROM node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293
WORKDIR /app
ENV NODE_ENV=production
COPY --from=build /app/package.json /app/next.config.ts ./
COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/public ./public
COPY --chown=node:node --from=build /app/.next ./.next
USER node
EXPOSE 3000
CMD ["npm", "start"]
