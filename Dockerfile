ARG TARGETPLATFORM
FROM --platform=$TARGETPLATFORM node:22-alpine

WORKDIR /app
ARG NPM_STRICT_SSL=true

COPY package.json ./
RUN npm config set strict-ssl "$NPM_STRICT_SSL" && npm install --omit=dev

COPY . .

ENV NODE_ENV=production
EXPOSE 8000

USER node

CMD ["node", "server.js"]
