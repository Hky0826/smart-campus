export function ActivityTimelineBar({ hours = [], selectedHour = null, onSelectHour }) {
  const maxClips = Math.max(1, ...hours.map((h) => h.clip_count || 0));

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-xs">
        <span className="font-bold text-slate-700 dark:text-slate-200">
          24-Hour Activity Timeline {selectedHour !== null ? `(Filtered: ${String(selectedHour).padStart(2, '0')}:00)` : '(Click an hour to filter)'}
        </span>
        <div className="flex items-center gap-3 text-[11px] text-slate-500">
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-indigo-500" /> Recognized
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-amber-500" /> Unknown
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-2.5 rounded-xs bg-red-500" /> Watchlist
          </span>
          {selectedHour !== null && (
            <button
              type="button"
              onClick={() => onSelectHour(null)}
              className="font-bold text-indigo-600 dark:text-indigo-400 hover:underline"
            >
              Show Full Day
            </button>
          )}
        </div>
      </div>

      <div className="grid grid-cols-24 gap-1 items-end h-20 px-2 pt-2 pb-1 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60">
        {hours.map((h) => {
          const isSelected = selectedHour === h.hour;
          const pct = h.clip_count > 0 ? Math.max(14, Math.round((h.clip_count / maxClips) * 100)) : 6;
          const color =
            h.watchlist_count > 0
              ? 'bg-red-500'
              : h.unknown_count > 0
                ? 'bg-amber-500'
                : h.clip_count > 0
                  ? 'bg-indigo-500'
                  : 'bg-slate-200 dark:bg-slate-800';
          return (
            <button
              key={h.hour}
              type="button"
              onClick={() => onSelectHour(isSelected ? null : h.hour)}
              title={`${h.label} — ${h.clip_count} clip(s), ${h.recognized_count} recognized, ${h.unknown_count} unknown, ${h.watchlist_count} watchlist`}
              className={`h-full flex flex-col justify-end items-center group rounded-t transition-all ${
                isSelected ? 'ring-2 ring-indigo-500 rounded-md bg-indigo-500/10' : ''
              }`}
            >
              <div
                style={{ height: `${pct}%` }}
                className={`w-full rounded-t-xs transition-opacity group-hover:opacity-85 ${color}`}
              />
            </button>
          );
        })}
      </div>

      <div className="flex justify-between text-[10px] font-mono text-slate-400 px-1">
        <span>00:00</span>
        <span>06:00</span>
        <span>12:00</span>
        <span>18:00</span>
        <span>23:00</span>
      </div>
    </div>
  );
}
