export function formatBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b < 1024) return `${b} B`;
  if (b < 1024 ** 2) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 ** 3) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${(b / 1024 ** 3).toFixed(2)} GB`;
}

export function formatSec(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

export function isoRangeFromPreset(preset) {
  const now = new Date();
  let start = new Date(now);
  if (preset === '1h') start = new Date(now.getTime() - 3600 * 1000);
  else if (preset === '6h') start = new Date(now.getTime() - 6 * 3600 * 1000);
  else if (preset === 'today') start.setHours(0, 0, 0, 0);
  else if (preset === '7d') start = new Date(now.getTime() - 7 * 86400 * 1000);
  else if (preset === '30d') start = new Date(now.getTime() - 30 * 86400 * 1000);
  else return { start: '', end: '' };
  return { start: start.toISOString(), end: now.toISOString() };
}

export const VALID_SECTIONS = new Set(['live', 'search', 'history', 'watchlist', 'cameras']);
