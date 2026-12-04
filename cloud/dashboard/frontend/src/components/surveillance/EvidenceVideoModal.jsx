import { useEffect, useRef, useState } from 'react';
import { Bookmark, Clock, Download, ShieldAlert, User, X } from 'lucide-react';
import { cloudApi, formatDateTime } from '../../lib/cloudApi';
import { useToast } from '../../providers/ToastProvider';
import { StatusBadge } from '../ui/StatusBadge';

function formatSec(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}

export function EvidenceVideoModal({ clip, initialOffsetSec = 0, onClose, onUpdated, onSelectUser }) {
  const videoRef = useRef(null);
  const toast = useToast();
  const [isBookmarked, setIsBookmarked] = useState(Boolean(clip?.is_bookmarked));
  const [note, setNote] = useState(clip?.bookmark_note || '');
  const [savingBookmark, setSavingBookmark] = useState(false);

  useEffect(() => {
    setIsBookmarked(Boolean(clip?.is_bookmarked));
    setNote(clip?.bookmark_note || '');
  }, [clip]);

  if (!clip) return null;

  const seekTo = (sec) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = Math.max(0, Number(sec) || 0);
    v.play().catch(() => {});
  };

  const handleSaveBookmark = async (nextBookmarked) => {
    setSavingBookmark(true);
    try {
      const updated = await cloudApi.patch(`/api/surveillance/clips/${clip.clip_id}/bookmark`, {
        is_bookmarked: nextBookmarked,
        bookmark_note: note,
      });
      setIsBookmarked(Boolean(updated.is_bookmarked));
      toast.success(
        updated.is_bookmarked
          ? 'Clip bookmarked and protected from 90-day retention purge.'
          : 'Bookmark removed.'
      );
      if (onUpdated) onUpdated(updated);
    } catch (err) {
      toast.error(err.message || 'Failed to update bookmark.');
    } finally {
      setSavingBookmark(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/75 backdrop-blur-xs p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-4xl max-h-[92vh] overflow-y-auto rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-2xl flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-5 py-4 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <h3 className="text-base font-extrabold text-slate-900 dark:text-slate-100 truncate">
                {clip.device_name} — Clip #{clip.clip_id}
              </h3>
              <StatusBadge variant={clip.camera_category === 'SURVEILLANCE' ? 'info' : 'success'}>
                {clip.camera_category === 'SURVEILLANCE' ? 'Surveillance Cam' : 'Access Control Gate'}
              </StatusBadge>
              {clip.has_watchlist_hit && (
                <StatusBadge variant="danger">Watchlist Hit</StatusBadge>
              )}
              {isBookmarked && (
                <StatusBadge variant="warning">Protected Evidence</StatusBadge>
              )}
            </div>
            <p className="text-xs text-slate-500 mt-0.5">
              {formatDateTime(clip.start_time)} · Duration {formatSec(clip.duration_seconds)} · {clip.resolution || 'HD'} · {clip.trigger_type}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Video Player */}
        <div className="bg-black flex items-center justify-center">
          <video
            ref={videoRef}
            key={clip.clip_id}
            src={clip.stream_url}
            controls
            autoPlay
            playsInline
            onLoadedMetadata={() => {
              if (initialOffsetSec > 0 && videoRef.current) {
                videoRef.current.currentTime = initialOffsetSec;
              }
            }}
            className="w-full max-h-[52vh] bg-black"
          />
        </div>

        {/* Details, Appearances & Evidence Actions */}
        <div className="p-5 grid grid-cols-1 lg:grid-cols-5 gap-5">
          {/* Appearances List with Jump-to-Timestamp */}
          <div className="lg:col-span-3 space-y-2.5">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
              <User className="w-3.5 h-3.5 text-indigo-500" />
              People Detected in This Clip ({(clip.appearances || []).length})
            </div>
            {(clip.appearances || []).length === 0 ? (
              <p className="text-xs text-slate-400">No person appearances indexed in this segment.</p>
            ) : (
              <div className="space-y-1.5 max-h-48 overflow-y-auto scrollbar-thin">
                {clip.appearances.map((a) => (
                  <div
                    key={a.appearance_id}
                    className="px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2 bg-slate-50/60 dark:bg-slate-950/60"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
                          {a.full_name}
                        </span>
                        <StatusBadge variant={a.recognition_status === 'RECOGNIZED' ? 'success' : 'warning'}>
                          {a.recognition_status}
                        </StatusBadge>
                      </div>
                      <div className="text-[11px] text-slate-500 mt-0.5">
                        {formatSec(a.first_seen_offset_sec)} – {formatSec(a.last_seen_offset_sec)}
                        {a.max_confidence ? ` · ${Math.round(a.max_confidence * 100)}% match` : ''}
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => seekTo(a.first_seen_offset_sec)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-500/25"
                      >
                        <Clock className="w-3 h-3" /> Jump {formatSec(a.first_seen_offset_sec)}
                      </button>
                      {a.user_id && onSelectUser && (
                        <button
                          type="button"
                          onClick={() => {
                            onSelectUser(a.user_id, a.full_name);
                            onClose();
                          }}
                          className="px-2 py-1 rounded-lg text-[11px] font-semibold border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300 hover:border-indigo-400"
                        >
                          All Footage
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Evidence Bookmark & Audited Export */}
          <div className="lg:col-span-2 space-y-3 border-t lg:border-t-0 lg:border-l border-slate-200 dark:border-slate-800 pt-4 lg:pt-0 lg:pl-5">
            <div className="text-xs font-bold uppercase tracking-wider text-slate-500 flex items-center gap-1.5">
              <ShieldAlert className="w-3.5 h-3.5 text-amber-500" />
              Evidence &amp; Retention
            </div>
            <p className="text-[11px] text-slate-500 leading-relaxed">
              {isBookmarked
                ? 'This clip is bookmarked and exempt from the automatic 90-day retention purge.'
                : `Scheduled for automatic cleanup after ${clip.retention_expires_at ? formatDateTime(clip.retention_expires_at) : '90 days'}.`}
            </p>
            <textarea
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional incident note (e.g. Case #2026-14)..."
              className="w-full rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-xs"
            />
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={savingBookmark}
                onClick={() => handleSaveBookmark(!isBookmarked)}
                className={`flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-bold transition-colors ${
                  isBookmarked
                    ? 'bg-amber-500 hover:bg-amber-600 text-slate-950'
                    : 'bg-indigo-600 hover:bg-indigo-700 text-white'
                }`}
              >
                <Bookmark className={`w-3.5 h-3.5 ${isBookmarked ? 'fill-current' : ''}`} />
                {isBookmarked ? 'Remove Bookmark' : 'Bookmark Evidence'}
              </button>
              <a
                href={clip.download_url}
                className="inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 hover:border-indigo-400"
              >
                <Download className="w-3.5 h-3.5" /> MP4
              </a>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
