import {
  AlertTriangle,
  Plus,
  Trash2,
  X,
} from 'lucide-react';
import { StatusBadge } from '../ui/StatusBadge';
import { LiveSecurityAlertsCard } from '../LiveSecurityAlertsCard';

export function WatchlistSection({
  handleAddWatchlist,
  handleRemoveWatchlist,
  jumpToUserFootage,
  loadingWatchlist,
  setWlReason,
  setWlSelectedUser,
  setWlSeverity,
  setWlUserQuery,
  watchlist,
  wlReason,
  wlSaving,
  wlSelectedUser,
  wlSeverity,
  wlUserPickerRes,
  wlUserQuery,
}) {
  return (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
          {/* Watchlist Management */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-2xl p-5 space-y-4 self-start">
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-base font-extrabold text-slate-900 dark:text-slate-100 flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-red-500" /> Surveillance Watchlist
                </h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  Flagged users immediately trigger high-priority alerts when spotted on any camera.
                </p>
              </div>
              <StatusBadge variant="danger">{watchlist.length} Flagged</StatusBadge>
            </div>

            <form onSubmit={handleAddWatchlist} className="space-y-3 p-3.5 rounded-xl bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
              <div className="relative">
                <label className="block text-[10px] font-bold uppercase text-slate-500 mb-1">Select User to Flag</label>
                {wlSelectedUser ? (
                  <div className="flex items-center justify-between px-3 py-2 rounded-xl border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50/50 dark:bg-indigo-500/10 text-xs font-bold">
                    <span>{wlSelectedUser.full_name} ({wlSelectedUser.email})</span>
                    <button type="button" onClick={() => setWlSelectedUser(null)} className="text-slate-400 hover:text-red-500">
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ) : (
                  <>
                    <input
                      type="text"
                      value={wlUserQuery}
                      onChange={(e) => setWlUserQuery(e.target.value)}
                      placeholder="Search user name or email..."
                      className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs"
                    />
                    {(wlUserPickerRes?.items || []).length > 0 && wlUserQuery.trim() && (
                      <div className="mt-1 max-h-40 overflow-y-auto rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 divide-y divide-slate-100 dark:divide-slate-800">
                        {wlUserPickerRes.items.map((u) => (
                          <button
                            key={u.user_id}
                            type="button"
                            onClick={() => {
                              setWlSelectedUser(u);
                              setWlUserQuery('');
                            }}
                            className="w-full px-3 py-2 text-left text-xs hover:bg-slate-50 dark:hover:bg-slate-800 flex justify-between"
                          >
                            <span className="font-bold">{u.full_name}</span>
                            <span className="text-slate-400 font-mono text-[10px]">{u.email}</span>
                          </button>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                <select
                  value={wlSeverity}
                  onChange={(e) => setWlSeverity(e.target.value)}
                  className="rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-xs font-bold"
                >
                  <option value="MEDIUM">MEDIUM</option>
                  <option value="HIGH">HIGH</option>
                  <option value="CRITICAL">CRITICAL</option>
                </select>
                <input
                  type="text"
                  required
                  value={wlReason}
                  onChange={(e) => setWlReason(e.target.value)}
                  placeholder="Reason (e.g. Suspended access / Security watch)"
                  className="sm:col-span-2 rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 px-3 py-2 text-xs"
                />
              </div>

              <button
                type="submit"
                disabled={!wlSelectedUser || !wlReason.trim() || wlSaving}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-bold bg-red-600 hover:bg-red-700 text-white disabled:opacity-40"
              >
                <Plus className="w-3.5 h-3.5" /> {wlSaving ? 'Adding...' : 'Add to Watchlist'}
              </button>
            </form>

            {loadingWatchlist ? (
              <p className="text-xs text-slate-400 text-center py-6">Loading watchlist...</p>
            ) : watchlist.length === 0 ? (
              <p className="text-xs text-slate-400 text-center py-6">No individuals currently on the surveillance watchlist.</p>
            ) : (
              <div className="divide-y divide-slate-100 dark:divide-slate-800 border border-slate-200 dark:border-slate-800 rounded-xl overflow-hidden">
                {watchlist.map((w) => (
                  <div key={w.watchlist_id} className="p-3 flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100 truncate">
                          {w.full_name}
                        </span>
                        <StatusBadge variant={w.severity === 'CRITICAL' ? 'danger' : 'warning'}>
                          {w.severity}
                        </StatusBadge>
                      </div>
                      <div className="text-[11px] text-slate-500 mt-0.5">{w.reason}</div>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => jumpToUserFootage(w.user_id, w.full_name)}
                        className="px-2.5 py-1 rounded-lg text-[11px] font-bold bg-indigo-50 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300"
                      >
                        Footage
                      </button>
                      <button
                        type="button"
                        onClick={() => handleRemoveWatchlist(w.watchlist_id, w.full_name)}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
                        title="Remove from watchlist"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Live Security Alerts Feed */}
          <div>
            <LiveSecurityAlertsCard />
          </div>
        </div>
  );
}
