# ==============================================================================
# Self-Hosted Haraka SMTP Relay & Outbound Mail Queue
# ==============================================================================
FROM node:20-alpine

WORKDIR /app

# Install Haraka locally inside the image so the service is 100% self-contained
COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund

# Copy default configuration, custom Smart Campus plugin, and dynamic entrypoint
COPY config/ ./config/
COPY plugins/ ./plugins/
COPY entrypoint.sh ./entrypoint.sh

RUN chmod +x /app/entrypoint.sh && \
    mkdir -p /app/queue /app/queue/sink /app/logs && \
    chown -R node:node /app

USER node

ENV HARAKA_HOST=0.0.0.0 \
    HARAKA_PORT=2525 \
    HARAKA_HOSTNAME=mail.smart-campus.local \
    HARAKA_LOGLEVEL=INFO \
    HARAKA_DELIVERY_MODE=outbound \
    HARAKA_QUEUE_DIR=/app/queue \
    HARAKA_SINK_DIR=/app/queue/sink

EXPOSE 2525

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=5 \
    CMD node -e "const net=require('net');const s=net.connect({host:'127.0.0.1',port:Number(process.env.HARAKA_PORT||2525)},()=>{s.end();process.exit(0);});s.on('error',()=>process.exit(1));setTimeout(()=>process.exit(1),3000);"

ENTRYPOINT ["/app/entrypoint.sh"]
