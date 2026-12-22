FROM node:24-bookworm-slim AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM node:24-bookworm-slim
ENV NODE_ENV=production HOST=0.0.0.0 PORT=3000 \
    DATABASE_PATH=/data/auth.sqlite VINEXT_TRUST_PROXY=1
WORKDIR /app
COPY --from=build /src/dist/standalone ./
RUN mkdir /data && chown node:node /data
USER node
VOLUME /data
EXPOSE 3000
# The unknown session makes the app read the database, so 401 means the
# server, its settings and the volume all work.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD ["node", "-e", \
  "fetch('http://127.0.0.1:'+process.env.PORT+'/api/deck/state',{headers:{cookie:'__Host-model_deck_session='+'0'.repeat(64)}}).then(r=>process.exit(r.status===401?0:1),()=>process.exit(1))"]
CMD ["node", "server.js"]
