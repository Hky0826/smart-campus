'use strict';

/**
 * Smart Campus Haraka Relay Plugin
 *
 * - Authorizes SMTP relaying for trusted internal/Docker CIDRs (or authenticated users).
 * - Logs structured Smart Campus notification metadata (X-Smart-Campus-Message-ID, etc.).
 * - Supports HARAKA_DELIVERY_MODE=sink for local/staging verification without sending
 *   external emails, while defaulting to Haraka's durable outbound queue (or smtp_forward).
 */

const fs = require('fs');
const path = require('path');

const DEFAULT_TRUSTED_CIDRS = [
  '127.0.0.1/32',
  '::1/128',
  '10.0.0.0/8',
  '172.16.0.0/12',
  '192.168.0.0/16',
];

function ipv4ToInt(ip) {
  const parts = ip.split('.');
  if (parts.length !== 4) return null;
  let num = 0;
  for (const part of parts) {
    const n = Number(part);
    if (!Number.isInteger(n) || n < 0 || n > 255) return null;
    num = (num << 8) | n;
  }
  return num >>> 0;
}

function normalizeIp(rawIp) {
  if (!rawIp) return '';
  const ip = String(rawIp).trim();
  if (ip.startsWith('::ffff:')) return ip.slice(7);
  return ip;
}

function ipMatchesCidr(rawIp, cidr) {
  const ip = normalizeIp(rawIp);
  const entry = String(cidr || '').trim();
  if (!entry) return false;
  if (!entry.includes('/')) return ip === entry;

  const [net, prefixStr] = entry.split('/');
  const prefix = Number(prefixStr);
  if (net === '::1') {
    return ip === '::1' || ip === '0:0:0:0:0:0:0:1';
  }
  const ipInt = ipv4ToInt(ip);
  const netInt = ipv4ToInt(net);
  if (ipInt === null || netInt === null || !Number.isInteger(prefix) || prefix < 0 || prefix > 32) {
    return false;
  }
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return (ipInt & mask) === (netInt & mask);
}

exports.register = function () {
  const rawCidrs = process.env.HARAKA_RELAY_CLIENTS || '';
  this.trustedCidrs = rawCidrs
    ? rawCidrs.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean)
    : DEFAULT_TRUSTED_CIDRS;

  this.requireAuth =
    String(process.env.HARAKA_REQUIRE_AUTH || '').toLowerCase() === 'true' &&
    Boolean(process.env.HARAKA_AUTH_USER && process.env.HARAKA_AUTH_PASS);

  this.deliveryMode = String(process.env.HARAKA_DELIVERY_MODE || 'outbound').toLowerCase();
  this.sinkDir = process.env.HARAKA_SINK_DIR || path.join(__dirname, '..', 'queue', 'sink');

  this.register_hook('connect', 'allow_trusted_relay');
  this.register_hook('rcpt', 'enforce_relay_policy');
  this.register_hook('data_post', 'log_notification_metadata');

  if (this.deliveryMode === 'sink') {
    this.register_hook('queue_outbound', 'sink_message');
    this.register_hook('queue', 'sink_message');
  }

  this.loginfo(
    `Smart Campus relay initialized (mode=${this.deliveryMode}, requireAuth=${this.requireAuth}, cidrs=${this.trustedCidrs.join(',')})`
  );
};

exports.allow_trusted_relay = function (next, connection) {
  if (this.requireAuth) {
    return next();
  }
  const remoteIp = connection.remote && connection.remote.ip;
  if (this.trustedCidrs.some((cidr) => ipMatchesCidr(remoteIp, cidr))) {
    connection.relaying = true;
    connection.loginfo(this, `Trusted relay enabled for ${remoteIp}`);
  }
  return next();
};

exports.enforce_relay_policy = function (next, connection, params) {
  if (connection.relaying) {
    return next(OK);
  }
  const rcpt = params && params[0] ? params[0].address() : 'unknown';
  connection.logwarn(this, `Rejected unauthenticated relay attempt for ${rcpt}`);
  return next(DENY, 'Relaying denied. Authenticate or connect from a trusted network.');
};

exports.log_notification_metadata = function (next, connection) {
  const txn = connection.transaction;
  if (txn) {
    const scMsgId = (txn.header.get('X-Smart-Campus-Message-ID') || '').trim();
    const subject = (txn.header.get('Subject') || '').trim();
    const rcpts = (txn.rcpt_to || []).map((r) => r.address()).join(', ');
    connection.loginfo(
      this,
      `Accepted email uuid=${txn.uuid} sc_msg_id=${scMsgId || 'none'} to=[${rcpts}] subject="${subject}"`
    );
  }
  return next();
};

exports.sink_message = function (next, connection) {
  const txn = connection.transaction;
  if (!txn) return next();

  try {
    fs.mkdirSync(this.sinkDir, { recursive: true });
    const safeUuid = String(txn.uuid || Date.now()).replace(/[^a-zA-Z0-9._-]/g, '_');
    const emlPath = path.join(this.sinkDir, `${safeUuid}.eml`);
    const metaPath = path.join(this.sinkDir, `${safeUuid}.json`);

    const meta = {
      uuid: txn.uuid,
      received_at: new Date().toISOString(),
      mail_from: txn.mail_from ? txn.mail_from.address() : '',
      rcpt_to: (txn.rcpt_to || []).map((r) => r.address()),
      subject: (txn.header.get('Subject') || '').trim(),
      smart_campus_message_id: (txn.header.get('X-Smart-Campus-Message-ID') || '').trim(),
    };
    fs.writeFileSync(metaPath, JSON.stringify(meta, null, 2), 'utf8');

    const writeStream = fs.createWriteStream(emlPath);
    writeStream.on('error', (err) => {
      connection.logerror(this, `Sink write failed: ${err.message}`);
      return next(DENYSOFT, 'Temporary local sink error');
    });
    writeStream.on('finish', () => {
      connection.loginfo(this, `Captured email to sink: ${emlPath}`);
      return next(OK, `Queued to local sink (${safeUuid})`);
    });
    txn.message_stream.pipe(writeStream);
  } catch (err) {
    connection.logerror(this, `Sink error: ${err.message}`);
    return next(DENYSOFT, 'Temporary local sink error');
  }
};
