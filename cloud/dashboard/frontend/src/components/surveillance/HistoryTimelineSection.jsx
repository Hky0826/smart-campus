import {
  Play,
  User,
} from 'lucide-react';
import { formatDateTime } from '../../lib/cloudApi';
import { StatusBadge } from '../ui/StatusBadge';
import { ActivityTimelineBar } from './ActivityTimelineBar';
import { formatSec } from './surveillanceUtils';

export function HistoryTimelineSection({
  accessControlCameras,
  historyCameraId,
  historyDate,
  historyHour,
  historyView,
  jumpToUserFootage,
  loadingTimeline,
  setActiveClip,
  setActiveClipOffset,
  setHistoryCameraId,
  setHistoryDate,
  setHistoryHour,
  setHistoryView,
  surveillanceCameras,
  timelineRes,
}) {
  return (
        <div className="space-y-5">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-4 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2.5">
                <select
                  value={historyCameraId}
                  onChange={(e) => {
                    setHistoryCameraId(e.target.value);
                    setHistoryHour(null);
                  }}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-xs font-bold"
                >
                  {surveillanceCameras.length > 0 && (
                    <optgroup label="Surveillance Cameras">
                      {surveillanceCameras.map((c) => (
                        <option key={c.device_id} value={c.device_id}>
                          {c.device_name} ({c.device_id})
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {accessControlCameras.length > 0 && (
                    <optgroup label="Access Control Gates & Kiosks">
                      {accessControlCameras.map((c) => (
                        <option key={c.device_id} value={c.device_id}>
                          {c.device_name} ({c.device_id})
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>

                <input
                  type="date"
                  value={historyDate}
                  onChange={(e) => {
                    setHistoryDate(e.target.value);
                    setHistoryHour(null);
                  }}
                  className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 px-3 py-2 text-xs font-bold"
                />
              </div>

              <div className="inline-flex rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-950 p-0.5">
                <button
                  type="button"
                  onClick={() => setHistoryView('clips')}
                  className={`px-3 py-1 rounded-lg text-xs font-bold ${
                    historyView === 'clips'
                      ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-xs'
                      : 'text-slate-500'
                  }`}
                >
                  Video Clips ({(timelineRes?.clips || []).length})
                </button>
                <button
                  type="button"
                  onClick={() => setHistoryView('sightings')}
                  className={`px-3 py-1 rounded-lg text-xs font-bold ${
                    historyView === 'sightings'
                      ? 'bg-white dark:bg-slate-800 text-indigo-600 dark:text-indigo-400 shadow-xs'
                      : 'text-slate-500'
                  }`}
                >
                  Sighting Snapshots ({(timelineRes?.sightings || []).length})
                </button>
              </div>
            </div>

            <ActivityTimelineBar
              hours={timelineRes?.hours || []}
              selectedHour={historyHour}
              onSelectHour={setHistoryHour}
            />
          </div>

          {loadingTimeline ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-12 text-center text-sm text-slate-500">
              Loading camera history...
            </div>
          ) : historyView === 'clips' ? (
            (timelineRes?.clips || []).length === 0 ? (
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-10 text-center text-xs text-slate-500">
                No recorded clips for this camera on {historyDate}
                {historyHour !== null ? ` at ${String(historyHour).padStart(2, '0')}:00` : ''}.
              </div>
            ) : (
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl divide-y divide-slate-100 dark:divide-slate-800 overflow-hidden">
                {timelineRes.clips.map((clip) => (
                  <div
                    key={clip.clip_id}
                    className="p-3.5 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/70 dark:hover:bg-slate-800/30"
                  >
                    <div className="flex items-center gap-3 min-w-0">
                      <button
                        type="button"
                        onClick={() => {
                          setActiveClip(clip);
                          setActiveClipOffset(0);
                        }}
                        className="w-10 h-10 rounded-xl bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 flex items-center justify-center shrink-0 hover:bg-indigo-600 hover:text-white transition-colors"
                      >
                        <Play className="w-4 h-4 fill-current ml-0.5" />
                      </button>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100">
                            {formatDateTime(clip.start_time)}
                          </span>
                          <StatusBadge variant="neutral">{formatSec(clip.duration_seconds)}</StatusBadge>
                          <StatusBadge variant="info">{clip.trigger_type}</StatusBadge>
                          {clip.has_watchlist_hit && <StatusBadge variant="danger">Watchlist</StatusBadge>}
                          {clip.is_bookmarked && <StatusBadge variant="warning">Bookmarked</StatusBadge>}
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5 truncate">
                          {clip.person_count} detected ·{' '}
                          {(clip.appearances || []).length > 0
                            ? clip.appearances.map((a) => a.full_name).join(', ')
                            : 'Empty scene (continuous recording)'}
                        </div>
                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => {
                        setActiveClip(clip);
                        setActiveClipOffset(0);
                      }}
                      className="px-3 py-1.5 rounded-xl text-xs font-bold border border-slate-200 dark:border-slate-700 hover:border-indigo-500 hover:text-indigo-600"
                    >
                      Play Clip
                    </button>
                  </div>
                ))}
              </div>
            )
          ) : (timelineRes?.sightings || []).length === 0 ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-10 text-center text-xs text-slate-500">
              No sighting snapshots recorded for this date/hour.
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
              {timelineRes.sightings.map((s) => (
                <div
                  key={s.log_id}
                  className="p-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex items-center gap-3"
                >
                  {s.image_url ? (
                    <img
                      src={s.image_url}
                      alt={s.full_name}
                      className="w-14 h-14 rounded-xl object-cover shrink-0 border border-slate-200 dark:border-slate-700"
                    />
                  ) : (
                    <div className="w-14 h-14 rounded-xl bg-slate-100 dark:bg-slate-800 flex items-center justify-center shrink-0">
                      <User className="w-5 h-5 text-slate-400" />
                    </div>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">{s.full_name}</div>
                    <div className="text-[11px] text-slate-500">{formatDateTime(s.timestamp)}</div>
                    <div className="flex items-center gap-1.5 mt-1">
                      <StatusBadge variant={s.recognition_status === 'RECOGNIZED' ? 'success' : 'warning'}>
                        {s.recognition_status}
                      </StatusBadge>
                      {s.user_id && (
                        <button
                          type="button"
                          onClick={() => jumpToUserFootage(s.user_id, s.full_name)}
                          className="text-[10px] font-bold text-indigo-600 hover:underline"
                        >
                          Footage →
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
  );
}
